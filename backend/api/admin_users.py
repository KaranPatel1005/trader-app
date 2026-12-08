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
from psycopg.errors import UniqueViolation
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
    one transaction. A pending invite for the email is refused before Supabase is asked, and a
    pending invite committed meanwhile (a double submit) is refused too. If the transaction
    fails, the auth user Supabase returned is deleted, unless a committed invite or profile
    refers to it; the original error always goes on."""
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
    except UniqueViolation:
        raise AdminError(409, PENDING) from None
    except Exception:
        await _delete_unreferenced(db, admin, link.user_id)
        raise
    return row, link


async def _delete_unreferenced(db: Database, admin, user_id: str) -> None:
    """Delete an auth user made for a failed invite, if nothing committed refers to it. Any
    error here is logged (type only) and swallowed, so it never hides the original one."""
    try:
        async with db.connection() as conn:
            if await store.auth_user_referenced(conn, user_id):
                return
        await admin.delete_user(user_id)
    except Exception as e:
        log.error("could not clean up the auth user of a failed invite: %s", type(e).__name__)


async def reissue_link(db: Database, admin, row: dict, *, actor: str | None, redirect_to: str,
                       expires_at: dt.datetime | None = None) -> tuple[dict, InviteLink]:
    """A fresh link for an open invite, with an audit row. If Supabase returns a different
    user, the invite follows it and that user gets the invited profile; expires_at is moved
    only when given."""
    link = await admin.generate_invite(row["email"], row["name"], redirect_to)
    async with db.transaction() as conn:
        if link.user_id != row["user_id"]:
            await store.upsert_invited_profile(conn, link.user_id, row["name"], row["email"],
                                               row["role"], row["created_by"])
        row = await store.update_invite_link(conn, row["id"], link.user_id, expires_at)
        await store.audit(conn, actor, "invite.link", row["id"],
                          {"email": row["email"], "name": row["name"], "invite_id": row["id"]})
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
    _, link = await reissue_link(state.db, state.admin, row, actor=user.id,
                                 redirect_to=welcome_url(state.settings.web_origin))
    return {"link": link.action_link}


@router.delete("/invites/{invite_id}")
async def revoke(invite_id: uuid.UUID, request: Request,
                 user: User = Depends(require_admin)) -> dict:
    """Revoke the invite. An invited user who never accepted is deleted from Supabase first, so
    a failed delete changes nothing and the call can be repeated; the deleted user's WebSockets
    are closed. An invite that points at the caller's own account is refused."""
    state = request.app.state
    row = await _invite_or_404(state.db, invite_id)
    if row["user_id"] is not None and str(row["user_id"]) == user.id:
        raise HTTPException(409, NOT_SELF)
    if row["accepted_at"] is None and row["user_id"] is not None:
        await state.admin.delete_user(row["user_id"])
        await state.hub.disconnect_user(str(row["user_id"]), 4403, "Account removed")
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


async def _record_disabled(state, actor: str, uid: str, disabled: bool,
                           revoke_invites: bool = False) -> dict:
    """Set the flag with its audit row (and, when asked, revoke the user's open invites with
    theirs) in one transaction; close the user's sockets when disabling; then ban or unban at
    Supabase. A Supabase failure answers 502 with the flag already set; repeating is safe."""
    async with state.db.transaction() as conn:
        await store.set_disabled(conn, uid, disabled)
        await store.audit(conn, actor, "user.disable" if disabled else "user.enable", uid, {})
        if revoke_invites:
            for row in await store.revoke_user_invites(conn, uid):
                await store.audit(conn, actor, "invite.revoke", row["id"],
                                  {"email": row["email"], "name": row["name"],
                                   "invite_id": row["id"]})
        profile = await store.profile_row(conn, uid)
    if disabled:
        await state.hub.disconnect_user(uid, 4403, "Account disabled")
    await state.admin.set_banned(uid, disabled)
    return profile


async def _set_disabled(request: Request, user: User, user_id: uuid.UUID,
                        disabled: bool) -> dict:
    _not_self(user, user_id)
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    return await _record_disabled(state, user.id, uid, disabled)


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
    """First disable the user, revoke their open invites and ban them at Supabase, so they
    cannot sign in again whatever fails later. Then remove them from the engine (wallets
    archived, open orders cancelled, audited) and delete the auth user, which deletes their
    rows. A Supabase failure answers 502 and repeating the delete is safe."""
    _not_self(user, user_id)
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    await _record_disabled(state, user.id, uid, True, revoke_invites=True)
    removed = await state.service.remove_user(uid, actor=user.id)
    await state.admin.delete_user(uid)
    return {"removed": True, "wallets_removed": removed}


@router.post("/users/{user_id}/wallet/reset")
async def reset_wallet(user_id: uuid.UUID, body: AmountIn, request: Request,
                       user: User = Depends(require_admin)) -> dict:
    state = request.app.state
    uid = (await _profile_or_404(state.db, user_id))["id"]
    return await state.service.reset_wallet(uid, body.amount, actor=user.id)
