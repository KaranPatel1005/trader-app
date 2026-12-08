"""The learner's profile, disclaimer and practice wallet."""
import dataclasses
import math

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator

from backend.auth.deps import User, current_user
from backend.db import store

router = APIRouter()


class AmountIn(BaseModel):
    model_config = ConfigDict(strict=True)
    amount: float

    @field_validator("amount")
    @classmethod
    def _finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("Amount must be a number")
        return v


def _profile(user: User) -> dict:
    return dataclasses.asdict(user)


def _wallet(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {"id": row["id"], "start_amount": row["start_amount"], "cash": row["cash"],
            "blocked_cash": row["blocked_cash"],
            "free_cash": round(row["cash"] - row["blocked_cash"], 2)}


@router.get("/me")
async def me(request: Request, user: User = Depends(current_user)) -> dict:
    limits = request.app.state.service.settings.wallet_limits
    async with request.app.state.db.connection() as conn:
        wallet = await store.active_wallet(conn, user.id)
        resets = await store.reset_count(conn, user.id)
    return {"profile": _profile(user), "wallet": _wallet(wallet), "reset_count": resets,
            "wallet_limits": {"min": limits.min, "max": limits.max,
                              "presets": list(limits.presets)}}


@router.post("/me/disclaimer")
async def accept_disclaimer(request: Request, user: User = Depends(current_user)) -> dict:
    """Record the first acceptance; a repeat call keeps the first time."""
    service, db = request.app.state.service, request.app.state.db
    async with db.transaction() as conn:
        await store.set_disclaimer(conn, user.id, service.clock.now())
        profile = await store.get_profile(conn, user.id)
    if profile is None:  # removed since current_user read it
        raise HTTPException(403, "Account not set up")
    return _profile(profile)


@router.post("/wallet", status_code=201)
async def open_wallet(body: AmountIn, request: Request,
                      user: User = Depends(current_user)) -> dict:
    return await request.app.state.service.open_wallet(user.id, body.amount)


@router.post("/wallet/reset")
async def reset_wallet(body: AmountIn, request: Request,
                       user: User = Depends(current_user)) -> dict:
    return await request.app.state.service.reset_wallet(user.id, body.amount)
