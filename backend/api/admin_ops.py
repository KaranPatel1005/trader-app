"""Admin operations: settings, the feed switch, lesson status, corporate actions, the audit log
and outages. super_admin only.

Every settings change goes through ExchangeService.reconfigure, which writes the settings row
and its audit row; nothing is saved here directly. Splits are validated by
ExchangeService.apply_split, whose refusals reach the caller as plain messages.
"""
import dataclasses
import datetime as dt
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, StrictBool, StrictInt, StrictStr

from backend.auth.deps import User, require_admin
from backend.db import store
from backend.settings_store import DEFAULTS, validate

router = APIRouter(prefix="/admin")

_SLUG = re.compile(r"[a-z0-9-]{1,80}")


class SettingIn(BaseModel):
    value: Any


class FeedIn(BaseModel):
    enabled: StrictBool


class LessonStatusIn(BaseModel):
    status: Literal["draft", "reviewed"]


class CorporateActionIn(BaseModel):
    """Request shape only; ExchangeService.apply_split checks the symbol, kind and ratio."""
    symbol: StrictStr
    kind: StrictStr
    ratio_num: StrictInt
    ratio_den: StrictInt
    ex_date: dt.date


async def _update_setting(request: Request, user: User, key: str, value: Any) -> None:
    if key not in DEFAULTS:
        raise HTTPException(404, f"Unknown setting: {key}")
    service = request.app.state.service
    try:
        cleaned = validate(key, value)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    await service.reconfigure(dataclasses.replace(service.settings, **{key: cleaned}),
                              user.id, key)


# --- settings -----------------------------------------------------------------------------------

@router.get("/settings")
async def get_settings(request: Request, user: User = Depends(require_admin)) -> dict:
    settings = request.app.state.service.settings
    return {key: settings.to_json(key) for key in DEFAULTS}


@router.put("/settings/{key}")
async def put_setting(key: str, body: SettingIn, request: Request,
                      user: User = Depends(require_admin)) -> dict:
    await _update_setting(request, user, key, body.value)
    return {"key": key, "value": request.app.state.service.settings.to_json(key)}


# --- feed ---------------------------------------------------------------------------------------

@router.get("/feed")
async def feed(request: Request, user: User = Depends(require_admin)) -> dict:
    return request.app.state.service.feed_status()


@router.post("/feed")
async def switch_feed(body: FeedIn, request: Request,
                      user: User = Depends(require_admin)) -> dict:
    await _update_setting(request, user, "feed_enabled", body.enabled)
    return request.app.state.service.feed_status()


# --- lessons ------------------------------------------------------------------------------------

@router.get("/lessons")
async def lessons(request: Request, user: User = Depends(require_admin)) -> list[dict]:
    async with request.app.state.db.connection() as conn:
        return await store.lesson_statuses(conn)


@router.put("/lessons/{slug}")
async def set_lesson(slug: str, body: LessonStatusIn, request: Request,
                     user: User = Depends(require_admin)) -> dict:
    if not _SLUG.fullmatch(slug):
        raise HTTPException(422, "Invalid lesson slug")
    state = request.app.state
    async with state.db.transaction() as conn:
        row = await store.set_lesson_status(conn, slug, body.status, user.id,
                                            state.service.clock.now())
        await store.audit(conn, user.id, "lesson.status", slug, {"status": body.status})
    return row


# --- corporate actions --------------------------------------------------------------------------

@router.post("/corporate-actions", status_code=201)
async def corporate_action(body: CorporateActionIn, request: Request,
                           user: User = Depends(require_admin)) -> dict:
    return await request.app.state.service.apply_split(
        user.id, body.symbol, body.kind, body.ratio_num, body.ratio_den, body.ex_date)


# --- audit and outages --------------------------------------------------------------------------

@router.get("/audit")
async def audit(request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100,
                user: User = Depends(require_admin)) -> list[dict]:
    async with request.app.state.db.connection() as conn:
        return await store.audit_rows(conn, limit)


@router.get("/outages")
async def outages(request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 50,
                  user: User = Depends(require_admin)) -> list[dict]:
    async with request.app.state.db.connection() as conn:
        return await store.outages(conn, limit)
