"""Verify Supabase login tokens (ES256/RS256) against the project's JWKS.

Error messages never contain the token.
"""
import datetime as dt
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx2
import jwt

_ALLOWED_ALGS = frozenset({"ES256", "RS256"})
_AUDIENCE = "authenticated"
_CACHE_SECONDS = 300.0  # a key set this old is refreshed on next use
_MAX_AGE_SECONDS = 6 * 3600.0  # kept through failed refreshes, but never trusted past this
_REFETCH_SECONDS = 60.0  # at most one fetch a minute while keys are loaded
_EMPTY_RETRY_SECONDS = 10.0  # while no keys are loaded at all, retry sooner
_LEEWAY_SECONDS = 10  # clock skew allowed on exp/iat/nbf
_FETCH_TIMEOUT = 5.0

_now = time.monotonic  # module-level so tests can move the clock


@dataclass(frozen=True)
class Claims:
    sub: str
    exp: dt.datetime
    email: str | None


class InvalidToken(Exception):
    """The token is missing, malformed, expired or not trusted. Never carries the token."""


class TokenVerifier:
    def __init__(self, supabase_url: str, fetch_jwks: Callable[[], dict] | None = None):
        self._jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
        self._issuer = f"{supabase_url}/auth/v1"
        self._fetch = fetch_jwks or self._fetch_jwks
        self._lock = threading.Lock()
        self._keys: jwt.PyJWKSet | None = None
        self._loaded_at = 0.0
        self._last_fetch: float | None = None

    def _fetch_jwks(self) -> dict:
        r = httpx2.get(self._jwks_url, timeout=_FETCH_TIMEOUT)
        r.raise_for_status()
        return r.json()

    def verify(self, token: str) -> Claims:
        try:
            return self._verify(token)
        except InvalidToken:
            raise
        except Exception as exc:
            raise InvalidToken(f"Invalid token ({type(exc).__name__})") from None

    def _verify(self, token: str) -> Claims:
        header = jwt.get_unverified_header(token)
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in _ALLOWED_ALGS:
            raise InvalidToken("Invalid token (algorithm not allowed)")
        if not isinstance(kid, str) or not kid:
            raise InvalidToken("Invalid token (no key id)")
        jwk = self._key_for(kid)
        if jwk is None:
            raise InvalidToken("Invalid token (unknown key id)")
        payload = jwt.decode(
            token,
            key=jwk,
            algorithms=[jwk.algorithm_name],
            audience=_AUDIENCE,
            issuer=self._issuer,
            leeway=_LEEWAY_SECONDS,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        if payload.get("role") != "authenticated":
            raise InvalidToken("Invalid token (role is not authenticated)")
        if payload.get("is_anonymous"):
            raise InvalidToken("Invalid token (anonymous user)")
        sub = payload["sub"]
        if not isinstance(sub, str) or not sub:
            raise InvalidToken("Invalid token (bad subject)")
        email = payload.get("email")
        return Claims(
            sub=sub,
            exp=dt.datetime.fromtimestamp(payload["exp"], dt.UTC),
            email=email if isinstance(email, str) else None,
        )

    def _key_for(self, kid: str) -> jwt.PyJWK | None:
        with self._lock:
            now = _now()
            if self._keys is not None and now - self._loaded_at >= _MAX_AGE_SECONDS:
                self._keys = None  # too old: never trust it, even if refreshes keep failing
            due = self._keys is None or now - self._loaded_at >= _CACHE_SECONDS
            if due and self._may_fetch(now):
                self._refresh(now)
            key = self._find(kid)
            if key is None and self._may_fetch(now):
                self._refresh(now)
                key = self._find(kid)
            return key

    def _may_fetch(self, now: float) -> bool:
        wait = _REFETCH_SECONDS if self._keys is not None else _EMPTY_RETRY_SECONDS
        return self._last_fetch is None or now - self._last_fetch >= wait

    def _refresh(self, now: float) -> None:
        self._last_fetch = now  # counts failed attempts too, so an outage is not hammered
        try:
            keys = jwt.PyJWKSet.from_dict(self._fetch())
        except Exception:
            return  # keep the last good set (up to _MAX_AGE_SECONDS); replace only on success
        self._keys, self._loaded_at = keys, now

    def _find(self, kid: str) -> jwt.PyJWK | None:
        if self._keys is None:
            return None
        return next((k for k in self._keys.keys if k.key_id == kid), None)
