"""FastAPI dependencies: the signed-in user and the admin gate."""
import datetime as dt
from dataclasses import dataclass
from typing import Protocol

import anyio.to_thread
from fastapi import Depends, HTTPException, Request

from backend.auth.tokens import InvalidToken, TokenVerifier


@dataclass(frozen=True)
class User:
    id: str
    email: str | None
    name: str | None
    role: str
    disabled: bool
    disclaimer_accepted_at: dt.datetime | None


class ProfileSource(Protocol):
    async def get(self, user_id: str) -> User | None: ...


def _not_signed_in() -> HTTPException:
    return HTTPException(401, "Not signed in", headers={"WWW-Authenticate": "Bearer"})


def _bearer_token(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


async def current_user(request: Request) -> User:
    token = _bearer_token(request)
    if token is None:
        raise _not_signed_in()
    verifier: TokenVerifier = request.app.state.verifier
    try:
        claims = await anyio.to_thread.run_sync(verifier.verify, token)
    except InvalidToken:
        raise _not_signed_in() from None
    profiles: ProfileSource = request.app.state.profiles
    user = await profiles.get(claims.sub)
    if user is None:
        raise HTTPException(403, "Account not set up")
    if user.disabled:
        raise HTTPException(403, "Account disabled")
    return user


async def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "super_admin":
        raise HTTPException(403, "Admins only")
    return user
