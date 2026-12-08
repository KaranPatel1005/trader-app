"""Admin routes: invites (Supabase invite links) and user management. super_admin only.

Every write adds an audit row in the same transaction. Invite audit rows hold the email, name
and invite id, never the link. Supabase calls are made outside any database transaction, so a
Supabase write never waits on a row this request holds.
"""
import datetime as dt
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from backend.api.me import AmountIn
from backend.auth.deps import User, require_admin
from backend.auth.supabase_admin import AdminError, InviteLink
from backend.db import store
from backend.db.database import Database

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin")

PENDING = "An invite for this email is already pending"
NO_LONGER_VALID = "Invite is no longer valid"
NOT_SELF = "You cannot change your own account here"
LATEST_ORDERS = 50


class InviteIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    email: Annotated[str, Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.strip().lower()


def welcome_url(web_origin: str) -> str:
    return f"{web_origin.rstrip('/')}/welcome"


def invite_json(row: dict, now: dt.datetime) -> dict:
    return {**row, "expired": row["expires_at"] <= now}


async def create_invite(db: Database, admin, *, email: str, name: str, role: str,
                        actor: str | None, now: dt.datetime, days: int,
                        redirect_to: str) -> tuple[dict, InviteLink]:
    """Ask Supabase for an invite link, then write the invite, the profile and the audit row in
    one transaction. A pending invite for the email is refused before Supabase is asked. If the
    transaction fails, the auth user Supabase just made is deleted before the error goes on."""
    async with db.connection() as conn:
        if await store.open_invite_exists(conn, email):
            raise AdminError(409, PENDING)
    link = await admin.generate_invite(email, name, redirect_to)
    try:
        async with db.transaction() as conn:
            row = await store.insert_invite(conn, email, name, role, link.user_id, actor, now,
                                            now + dt.timedelta(days=days))
            await store.upsert_invited_profile(conn, link.user_id, name, email, role, actor)
            await store.audit(conn, actor, "invite.create", row["id"],
                              {"email": email, "name": name, "invite_id": row["id"]})
    except Exception:
        try:
            await admin.delete_user(link.user_id)
        except AdminError:
            log.error("could not delete the auth user of a failed invite")
        raise
    return row, link


def _not_self(user: User, user_id: uuid.UUID) -> None:
    if str(user_id) == user.id:
        raise HTTPException(409, NOT_SELF)


async def _profile_or_404(db: Database, user_id: uuid.UUID) -> dict:
    async with db.connection() as conn:
        profile = await store.profile_row(conn, str(user_id))
    if profile is None:
        raise HTTPException(404, "User not found")
    return profile


async def _invite_or_404(db: Database, invite_id: uuid.UUID) -> dict:
    async with db.connection() as conn:
        row = await store.get_invite(conn, str(invite_id))
    if row is None:
        raise HTTPException(404, "Invite not found")
    return row


# --- invites ------------------------------------------------------------------------------------

@router.post("/invites", status_code=201)
async def invite(body: InviteIn, request: Request, user: User = Depends(require_admin)) -> dict:
    state = request.app.state
    now = state.service.clock.now()
    row, link = await create_invite(
        state.db, state.admin, email=body.email, name=body.name, role="learner", actor=user.id,
        now=now, days=state.service.settings.invite_days,
        redirect_to=welcome_url(state.settings.web_origin))
    return {"invite": invite_json(row, now), "link": link.action_link}


@router.get("/invites")
async def pending_invites(request: Request, user: User = Depends(require_admin)) -> list[dict]:
    state = request.app.state
    now = state.service.clock.now()
    async with state.db.connection() as conn:
        rows = await store.open_invites(conn)
    return [invite_json(r, now) for r in rows]


@router.post("/invites/{invite_id}/link")
async def fresh_link(invite_id: uuid.UUID, request: Request,
                     user: User = Depends(require_admin)) -> dict:
    state = request.app.state
    row = await _invite_or_404(state.db, invite_id)
    if (row["revoked"] or row["accepted_at"] is not None
            or row["expires_at"] <= state.service.clock.now()):
        raise HTTPException(409, NO_LONGER_VALID)
    link = await state.admin.generate_invite(row["email"], row["name"],
                                             welcome_url(state.settings.web_origin))
    async with state.db.transaction() as conn:
        await store.audit(conn, user.id, "invite.link", row["id"],
                          {"email": row["email"], "name": row["name"], "invite_id": row["id"]})
    return {"link": link.action_link}


@router.delete("/invites/{invite_id}")
async def revoke(invite_id: uuid.UUID, request: Request,
                 user: User = Depends(require_admin)) -> dict:
    """Revoke the invite. An invited user who never accepted is deleted from Supabase first, so
    a failed delete changes nothing and the call can be repeated."""
    state = request.app.state
    row = await _invite_or_404(state.db, invite_id)
    if row["accepted_at"] is None and row["user_id"] is not None:
        await state.admin.delete_user(row["user_id"])
    async with state.db.transaction() as conn:
        row = await store.revoke_invite(conn, row["id"])
        await store.audit(conn, user.id, "invite.revoke", row["id"],
                          {"email": row["email"], "name": row["name"], "invite_id": row["id"]})
    return invite_json(row, state.service.clock.now())


# --- users --------------------------------------------------------------------------------------

def _summary(row: dict) -> dict:
    wallet_keys = ("wallet_id", "cash", "blocked_cash", "start_amount")
    profile = {k: v for k, v in row.items()
               if k not in wallet_keys and k not in ("reset_count", "open_orders")}
    wallet = None
    if row["wallet_id"] is not None:
        wallet = {"cash": row["cash"], "start_amount": row["start_amount"],
                  "free_cash": round(row["cash"] - row["blocked_cash"], 2)}
    return {**profile, "active_wallet": wallet, "reset_count": row["reset_count"],
            "open_orders": row["open_orders"]}


@router.get("/users")
async def users(request: Request, user: User = Depends(require_admin)) -> list[dict]:
    async with request.app.state.db.connection() as conn:
        rows = await store.admin_users(conn)
    return [_summary(r) for r in rows]


@router.get("/users/{user_id}")
async def user_detail(user_id: uuid.UUID, request: Request,
                      user: User = Depends(require_admin)) -> dict:
    db = request.app.state.db
    profile = await _profile_or_404(db, user_id)
    uid = profile["id"]
    async with db.connection() as conn:
        return {"profile": profile,
                "wallets": await store.user_wallets(conn, uid),
                "orders": await store.latest_orders(conn, uid, LATEST_ORDERS),
                "positions": await store.user_book(conn, "positions", uid),
                "holdings": await store.user_book(conn, "holdings", uid),
                "lesson_progress": await store.lesson_progress(conn, uid)}


async def _set_disabled(request: Request, user: User, user_id: uuid.UUID,
                        disabled: bool) -> dict:
    """Record the change (with its audit row), close the user's sockets when disabling, then
    ban or unban at Supabase. A Supabase failure answers 502; repeating the call is safe."""
    _not_self(user, user_id)
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    async with state.db.transaction() as conn:
        await store.set_disabled(conn, uid, disabled)
        await store.audit(conn, user.id, "user.disable" if disabled else "user.enable", uid, {})
        profile = await store.profile_row(conn, uid)
    if disabled:
        await state.hub.disconnect_user(uid, 4403, "Account disabled")
    await state.admin.set_banned(uid, disabled)
    return profile


@router.post("/users/{user_id}/disable")
async def disable(user_id: uuid.UUID, request: Request,
                  user: User = Depends(require_admin)) -> dict:
    return await _set_disabled(request, user, user_id, True)


@router.post("/users/{user_id}/enable")
async def enable(user_id: uuid.UUID, request: Request,
                 user: User = Depends(require_admin)) -> dict:
    return await _set_disabled(request, user, user_id, False)


@router.delete("/users/{user_id}")
async def remove(user_id: uuid.UUID, request: Request,
                 user: User = Depends(require_admin)) -> dict:
    """Remove the user from the engine (wallets archived, open orders cancelled, audited), then
    delete the auth user, which deletes their rows. If Supabase fails after the engine removal
    the answer is 502, and repeating the delete is safe."""
    _not_self(user, user_id)
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    removed = await state.service.remove_user(uid, actor=user.id)
    await state.admin.delete_user(uid)
    return {"removed": True, "wallets_removed": removed}


@router.post("/users/{user_id}/wallet/reset")
async def reset_wallet(user_id: uuid.UUID, body: AmountIn, request: Request,
                       user: User = Depends(require_admin)) -> dict:
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    return await state.service.reset_wallet(uid, body.amount, actor=user.id)
