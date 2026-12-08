"""Deterministic fake price feed: one random step per second of the session."""
import datetime as dt
import random
import zlib
from datetime import date

from backend.clock import Clock
from backend.market.provider import Quote
from engine.calendar import SessionClock, load_holidays
from engine.core import CLOSE, IST, OPEN, Bar, round_half_tick

_TICK = 0.05
_SESSION_SECONDS = 22_500  # 09:15:00 to 15:29:59
_MAX_CACHED_DAYS = 2
_MAX_LOOKBACK_DAYS = 30


class FakeProvider:
    def __init__(self, clock: Clock, seed: int = 0) -> None:
        self._clock = clock
        self._seed = seed
        self._sessions = SessionClock(load_holidays())
        self._paths: dict[tuple[str, date], list[float]] = {}

    # ---------------------------------------------------------------- calendar

    def _last_trading_day(self, d: date) -> date:
        """`d` if it is a trading day, else the closest earlier one."""
        for _ in range(_MAX_LOOKBACK_DAYS):
            if self._sessions.is_trading_day(d):
                return d
            d -= dt.timedelta(days=1)
        raise ValueError("no trading day found; is the holiday calendar loaded?")

    def _previous_trading_day(self, d: date) -> date:
        return self._last_trading_day(d - dt.timedelta(days=1))

    # ------------------------------------------------------------------- paths

    def _path(self, symbol: str, day: date) -> list[float]:
        key = (symbol, day)
        path = self._paths.get(key)
        if path is None:
            path = self._build_path(symbol, day)
            self._paths[key] = path
            days = sorted({d for _, d in self._paths})
            for old in days[:-_MAX_CACHED_DAYS]:
                for k in [k for k in self._paths if k[1] == old]:
                    del self._paths[k]
        return path

    def _build_path(self, symbol: str, day: date) -> list[float]:
        price = round_half_tick(100 + zlib.crc32(symbol.encode()) % 4900)
        rng = random.Random(f"{self._seed}|{symbol}|{day}")
        path: list[float] = []
        for _ in range(_SESSION_SECONDS):
            price = max(_TICK, round_half_tick(price * (1 + rng.gauss(0, 0.0002))))
            path.append(price)
        return path

    def _resolve(self, symbol: str, now: dt.datetime) -> tuple[list[float], int]:
        """The path in force at `now` and the index of the last second seen (-1 before the open)."""
        today = now.date()
        if self._sessions.is_trading_day(today):
            if now.time() < OPEN:
                return self._path(symbol, today), -1
            if now.time() < CLOSE:
                start = dt.datetime.combine(today, OPEN, tzinfo=IST)
                return self._path(symbol, today), int((now - start).total_seconds())
            return self._path(symbol, today), _SESSION_SECONDS - 1
        return self._path(symbol, self._last_trading_day(today)), _SESSION_SECONDS - 1

    # --------------------------------------------------------------- interface

    async def get_ltp(self, symbols: list[str]) -> dict[str, float]:
        now = self._clock.now().astimezone(IST)
        out = {}
        for s in symbols:
            path, i = self._resolve(s, now)
            out[s] = path[max(i, 0)]
        return out

    async def get_quote(self, symbol: str) -> Quote:
        now = self._clock.now().astimezone(IST)
        path, i = self._resolve(symbol, now)
        seen = path[: max(i, 0) + 1]
        day = now.date() if self._sessions.is_trading_day(now.date()) else self._last_trading_day(now.date())
        prev = self._path(symbol, self._previous_trading_day(day))[-1]
        return Quote(symbol=symbol, ltp=seen[-1], open=path[0], high=max(seen), low=min(seen),
                     prev_close=prev, at=now)

    async def get_intraday_candles(self, symbol: str, day: date, interval_minutes: int = 1) -> list[Bar]:
        if interval_minutes < 1:
            raise ValueError("interval_minutes must be >= 1")
        now = self._clock.now().astimezone(IST)
        if day > now.date() or not self._sessions.is_trading_day(day):
            return []
        path = self._path(symbol, day)
        open_dt = dt.datetime.combine(day, OPEN, tzinfo=IST)
        step = interval_minutes * 60
        bars = []
        for start in range(0, _SESSION_SECONDS, step):
            end = min(start + step, _SESSION_SECONDS)
            if open_dt + dt.timedelta(seconds=end) > now:
                break
            seg = path[start:end]
            bars.append(Bar(open_dt + dt.timedelta(seconds=start), seg[0], max(seg), min(seg), seg[-1], 0))
        return bars
