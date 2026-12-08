"""GrowwSession: the daily Groww TOTP login. The access token lives in memory only, inside the client.

The Keychain secrets are read per attempt inside the worker thread and never kept on the instance.
"""
import asyncio
import datetime as dt
import logging
from collections.abc import Callable
from datetime import time, timedelta

import pyotp
from pydantic import SecretStr

from backend.clock import Clock
from backend.market.groww_client import PricesOnlyClient
from backend.market.keychain import read_secret
from backend.market.provider import NotLoggedIn
from engine.calendar import SessionClock
from engine.core import IST

log = logging.getLogger(__name__)

LOGIN_AT = time(8, 45)
EXPIRES_AT = time(6, 0)
RETRY = timedelta(minutes=5)
DAILY_ATTEMPT_CAP = 120
OFF_WINDOW_CAP = 10
WINDOW_END = time(15, 30)
LOGIN_TIMEOUT = 45.0  # seconds; the SDK client constructor makes a GET with no timeout, so the attempt is bounded here

NOT_LOGGED_IN = "Price feed not logged in"


def default_totp(secret: SecretStr) -> str:
    return pyotp.TOTP(secret.get_secret_value()).now()


def _attempt(read, totp, login):
    """Runs in a worker thread: read both secrets, compute the code, log in. Nothing is kept."""
    token = read("totp_token")
    secret = read("totp_secret")
    code = totp(secret)
    return login(token, code)


class GrowwSession:
    def __init__(self, clock: Clock, sessions: SessionClock, enabled: Callable[[], bool],
                 read=read_secret, login=PricesOnlyClient.login, totp=default_totp,
                 login_timeout: float = LOGIN_TIMEOUT) -> None:
        self._clock = clock
        self._sessions = sessions
        self._enabled = enabled
        self._read = read
        self._login = login
        self._totp = totp
        self._login_timeout = login_timeout
        self._attempt_seq = 0
        self._lock = asyncio.Lock()
        self._client: PricesOnlyClient | None = None
        self._minted_at: dt.datetime | None = None
        self._last_attempt: dt.datetime | None = None
        self._count_day: dt.date | None = None
        self._attempts_today = 0
        self._off_window_today = 0
        self.last_error: str | None = None

    def __repr__(self) -> str:
        return f"GrowwSession(logged_in={self._valid(self._now())})"

    def _now(self) -> dt.datetime:
        return self._clock.now().astimezone(IST)

    @staticmethod
    def _boundary(now: dt.datetime) -> dt.datetime:
        """The most recent 06:00 IST at or before now."""
        today = dt.datetime.combine(now.date(), EXPIRES_AT, tzinfo=IST)
        return today if now >= today else today - timedelta(days=1)

    def _valid(self, now: dt.datetime) -> bool:
        return (self._client is not None and self._minted_at is not None
                and self._minted_at >= self._boundary(now))

    def _in_window(self, now: dt.datetime) -> bool:
        return self._sessions.is_trading_day(now.date()) and LOGIN_AT <= now.time() < WINDOW_END

    def _roll_counters(self, now: dt.datetime) -> None:
        if self._count_day != now.date():
            self._count_day = now.date()
            self._attempts_today = 0
            self._off_window_today = 0

    def _drop_if_expired(self, now: dt.datetime) -> None:
        if self._client is not None and not self._valid(now):
            self._client = None
            self._minted_at = None

    def due(self, now: dt.datetime) -> bool:
        now = now.astimezone(IST)
        if not self._sessions.is_trading_day(now.date()) or now.time() < LOGIN_AT:
            return False
        today_six = dt.datetime.combine(now.date(), EXPIRES_AT, tzinfo=IST)
        return self._client is None or self._minted_at is None or self._minted_at < today_six

    async def client(self) -> PricesOnlyClient:
        if not self._enabled():
            raise NotLoggedIn(NOT_LOGGED_IN)
        now = self._now()
        self._drop_if_expired(now)
        if self._valid(now):
            return self._client
        await self.ensure_login(force=False)
        if not self._enabled() or not self._valid(self._now()):
            raise NotLoggedIn(NOT_LOGGED_IN)
        return self._client

    async def ensure_login(self, force: bool = False) -> bool:
        if not self._enabled():
            return False
        # The lock is held only while an attempt is in flight (every other path inside it is synchronous),
        # and that attempt has already bumped the counter, so a caller arriving now must wait for a change
        # past the in-flight attempt's number before it may try again.
        seen_seq = self._attempt_seq - (1 if self._lock.locked() else 0)
        async with self._lock:
            now = self._now()
            self._drop_if_expired(now)
            if self._valid(now):
                return True
            if not self._enabled():
                return False
            # Another caller made an attempt while this one waited for the lock: share its outcome
            # instead of trying again, even with force=True (force skips the spacing, not this).
            if self._attempt_seq != seen_seq:
                return False
            if not force and self._last_attempt is not None and now - self._last_attempt < RETRY:
                return False
            self._roll_counters(now)
            if self._attempts_today >= DAILY_ATTEMPT_CAP:
                return False
            in_window = self._in_window(now)
            if not in_window and self._off_window_today >= OFF_WINDOW_CAP:
                return False
            self._last_attempt = now
            self._attempt_seq += 1
            self._attempts_today += 1
            if not in_window:
                self._off_window_today += 1
            try:
                # On timeout the worker thread may linger, but the lock is freed and the attempt counts as failed.
                client = await asyncio.wait_for(
                    asyncio.to_thread(_attempt, self._read, self._totp, self._login),
                    timeout=self._login_timeout)
            except Exception as e:  # TimeoutError included
                self.last_error = type(e).__name__
                log.warning("groww login failed: %s", type(e).__name__)
                return False
            self._client = client
            self._minted_at = self._now()
            self.last_error = None
            return True

    def on_rejected(self) -> None:
        self._client = None
        self._minted_at = None

    def status(self) -> dict:
        now = self._now()
        logged_in = self._valid(now)
        self._roll_counters(now)
        next_try = None
        if not logged_in and self._last_attempt is not None:
            next_try = (self._last_attempt + RETRY).isoformat()
        return {
            "logged_in": logged_in,
            "logged_in_at": self._minted_at.isoformat() if logged_in else None,
            "last_error": self.last_error,
            "next_try_at": next_try,
            "attempts_today": self._attempts_today,
            "message": None if logged_in else NOT_LOGGED_IN,
        }
