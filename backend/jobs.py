"""DailyJobs: the backend's housekeeping loop, one step every few seconds.

Each step runs these in order, one after another (never concurrently), each isolated so one failing
cannot stop the others; a failure is logged as its exception type name only:

1. The scheduled Groww login: when the feed is switched on, before 15:30, and the session says it is due
   (08:45 on trading days, then its own 5-minute retry spacing). After 15:30 only on-demand logins happen
   (Decision 3), so failed scheduled retries cannot use up the off-window sub-cap.
2. The day saver, at most once per SAVER_EVERY (its empty runs still query the fills table; it gates
   only runs that find work).
3. Keep-awake: on from 08:25 to 16:00 IST on trading days, and up to 16:30 while the day saver still has
   today's files pending (Decision 10).
4. The tunnel address, every TUNNEL_EVERY: a new quick-tunnel address is written to backend_endpoint; a
   failed write is retried at the next read (Decision 11).
5. Plain-log rotation, once per date after 00:05: launchd's stdout/stderr files are copied into
   yesterday's dated copy and truncated, keeping 7 (Decision 12). After a restart on the same date it
   runs again, and rotate_plain appends, so nothing is lost.
"""
import asyncio
import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from datetime import time, timedelta
from pathlib import Path

from backend.clock import Clock
from backend.logs import rotate_plain
from backend.market.groww_session import WINDOW_END as LOGIN_WINDOW_END
from backend.ops.keepawake import KeepAwake
from engine.calendar import SessionClock
from engine.core import IST

log = logging.getLogger(__name__)

SAVER_EVERY = timedelta(seconds=60)
TUNNEL_EVERY = timedelta(seconds=30)
ROTATE_AFTER = time(0, 5)
ROTATE_KEEP = 7
STEP_SECONDS = 5.0


class DailyJobs:
    def __init__(self, clock: Clock, sessions: SessionClock, *, groww, saver, awake: KeepAwake,
                 endpoint_writer: Callable[[str], Awaitable[None]] | None,
                 tunnel_reader: Callable[[], Awaitable[str | None]] | None,
                 plain_logs: list[Path], feed_enabled: Callable[[], bool] = lambda: True) -> None:
        self._clock = clock
        self._sessions = sessions
        self._groww = groww
        self._saver = saver
        self._awake = awake
        self._endpoint_writer = endpoint_writer
        self._tunnel_reader = tunnel_reader
        self._plain_logs = list(plain_logs)
        self._feed_enabled = feed_enabled
        self._saver_at: dt.datetime | None = None
        self._tunnel_at: dt.datetime | None = None
        self._written: str | None = None
        self._rotated: dt.date | None = None

    def __repr__(self) -> str:
        return "DailyJobs()"

    async def run_once(self) -> None:
        now = self._clock.now().astimezone(IST)
        for name, step in (("login", self._login), ("day saver", self._save),
                           ("keep-awake", self._keep_awake), ("tunnel", self._tunnel),
                           ("log rotation", self._rotate)):
            try:
                await step(now)
            except Exception as e:
                log.warning("daily jobs: %s failed: %s", name, type(e).__name__)

    async def _login(self, now: dt.datetime) -> None:
        if (self._groww is not None and now.time() < LOGIN_WINDOW_END and self._feed_enabled()
                and self._groww.due(now)):
            await self._groww.ensure_login()

    async def _save(self, now: dt.datetime) -> None:
        if self._saver is None:
            return
        if self._saver_at is not None and now - self._saver_at < SAVER_EVERY:
            return
        self._saver_at = now
        await self._saver.run_once()

    async def _keep_awake(self, now: dt.datetime) -> None:
        t = now.time()
        start, end = KeepAwake.WINDOW
        late = self._saver is not None and self._saver.pending_today and t < KeepAwake.LATEST
        self._awake.set(self._sessions.is_trading_day(now.date()) and (start <= t < end or late))

    async def _tunnel(self, now: dt.datetime) -> None:
        if self._tunnel_reader is None or self._endpoint_writer is None:
            return
        if self._tunnel_at is not None and now - self._tunnel_at < TUNNEL_EVERY:
            return
        self._tunnel_at = now
        url = await self._tunnel_reader()
        if url is None or url == self._written:
            return
        await self._endpoint_writer(url)
        self._written = url

    async def _rotate(self, now: dt.datetime) -> None:
        today = now.date()
        if self._rotated == today or now.time() < ROTATE_AFTER:
            return
        self._rotated = today
        for path in self._plain_logs:
            try:
                rotate_plain(path, keep=ROTATE_KEEP, day=today - timedelta(days=1))
            except Exception as e:
                log.warning("daily jobs: rotating a plain log failed: %s", type(e).__name__)

    async def run_forever(self, stop: asyncio.Event, every: float = STEP_SECONDS) -> None:
        while not stop.is_set():
            try:
                await self.run_once()
            except Exception as e:
                log.warning("daily jobs step failed: %s", type(e).__name__)
            try:
                await asyncio.wait_for(stop.wait(), every)
            except TimeoutError:
                pass
