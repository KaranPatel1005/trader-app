"""The day saver: from 15:45 IST, each traded (symbol, IST day)'s 1-minute candles go to the
private `stock-days` bucket as one gzip JSON file, recorded by a `stock_days` row (spec §8,
Decision 9).

Order: upload first (upsert), then `insert … on conflict do nothing`, so a failure between the two
is repaired by the next run. At most PER_RUN files a run. Earlier days are backfilled at any time;
days older than GIVE_UP_AFTER_DAYS are never fetched and get one warning each per process.

The RUN_EVERY timer starts at a run that found pending pairs (one that called the provider or
storage). A run that is switched off, or that found nothing pending, does not start it, so the
15:45 run is not held back by an empty run a minute earlier.

Log lines carry exception type names only, never messages.
"""
import datetime as dt
import gzip
import json
import logging
import re
from collections.abc import Callable
from datetime import date, time, timedelta

from backend.clock import Clock
from backend.db import store
from backend.db.database import Database
from backend.market.provider import MarketDataProvider, NotLoggedIn
from engine.calendar import SessionClock

log = logging.getLogger(__name__)

SAVE_FROM = time(15, 45)
RUN_EVERY = timedelta(minutes=5)
PER_RUN = 20
GIVE_UP_AFTER_DAYS = 85

_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]{0,19}")


def object_path(symbol: str, day: date) -> str:
    return f"{day:%Y/%m/%d}/{symbol}.json.gz"


def payload(symbol: str, day: date, bars) -> bytes:
    return gzip.compress(json.dumps({
        "symbol": symbol, "day": day.isoformat(), "interval": 1,
        "bars": [{"t": b.t.isoformat(), "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": b.v}
                 for b in bars],
    }).encode())


class DaySaver:
    def __init__(self, db: Database, provider: MarketDataProvider, storage, clock: Clock,
                 sessions: SessionClock, enabled: Callable[[], bool]):
        self._db = db
        self._provider = provider
        self._storage = storage
        self._clock = clock
        self._sessions = sessions
        self._enabled = enabled
        self._last_run: dt.datetime | None = None
        self._bucket_ready = False
        self._given_up: set[tuple[str, date]] = set()
        self._today_done: date | None = None  # the day a run last found all of its files saved

    def _saving_today(self, now: dt.datetime) -> bool:
        return self._sessions.is_trading_day(now.date()) and now.time() >= SAVE_FROM

    @property
    def pending_today(self) -> bool:
        """True from 15:45 on a trading day until a run finds all of today's files saved. No I/O:
        before any run today it assumes files are pending. False while the feed is off."""
        now = self._clock.now()
        return (self._enabled() and self._saving_today(now)
                and self._today_done != now.date())

    async def run_once(self) -> int:
        """Save up to PER_RUN pending files; returns how many were saved."""
        now = self._clock.now()
        if self._last_run is not None and now - self._last_run < RUN_EVERY:
            return 0
        if not self._enabled():
            return 0
        today = now.date()
        saving_today = self._saving_today(now)
        until = today if saving_today else today - timedelta(days=1)
        since = today - timedelta(days=GIVE_UP_AFTER_DAYS)
        async with self._db.connection() as conn:
            pending = await store.pending_stock_days(conn, since, until)
            old = await store.pending_stock_days(conn, date.min, since - timedelta(days=1))
        self._warn_given_up(old)
        if not pending:
            if saving_today:
                self._today_done = today
            return 0
        self._last_run = now
        if not self._bucket_ready:
            try:
                await self._storage.ensure_bucket()
            except Exception as e:
                log.warning("day saver: ensure bucket failed: %s", type(e).__name__)
                return 0
            self._bucket_ready = True
        batch = pending[:PER_RUN]
        saved: set[tuple[str, date]] = set()
        for symbol, day in batch:
            try:
                if await self._save(symbol, day):
                    saved.add((symbol, day))
            except NotLoggedIn:
                log.warning("day saver: run ended: NotLoggedIn")
                break
            except Exception as e:
                log.warning("day saver: %s %s failed: %s", symbol, day, type(e).__name__)
        if saving_today and all(p in saved for p in pending if p[1] == today):
            self._today_done = today
        return len(saved)

    async def _save(self, symbol: str, day: date) -> bool:
        if not _SYMBOL.fullmatch(symbol):
            log.warning("day saver: skipped a pair on %s: bad symbol", day)
            return False
        bars = await self._provider.get_intraday_candles(symbol, day, interval_minutes=1)
        if not bars:
            return False
        path = object_path(symbol, day)
        await self._storage.upload(path, payload(symbol, day, bars))
        async with self._db.transaction() as conn:
            await store.insert_stock_day(conn, symbol, day, f"stock-days/{path}", len(bars),
                                         self._clock.now())
        return True

    def _warn_given_up(self, old: list[tuple[str, date]]) -> None:
        for pair in old:
            if pair not in self._given_up:
                self._given_up.add(pair)
                log.warning("day saver: %s %s given up", *pair)
