"""GrowwProvider: the MarketDataProvider over the Groww session, the shared rate limiter and a worker thread.

Every call: get the logged-in client from the session, take a limiter slot, run the SDK call in a thread
(bounded by a timeout). Only backend exception types are named here; SDK errors were already translated inside
the client wrapper. Errors are built inside `except` and raised after it, so they carry no __context__.
"""
import asyncio
import datetime as dt
import logging
import math
from datetime import date

from backend.clock import Clock
from backend.market.groww_client import CALL_TIMEOUT, MAX_LTP_SYMBOLS
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.provider import ProviderUnavailable, Quote, TokenRejected
from engine.core import CLOSE, IST, OPEN, Bar

log = logging.getLogger(__name__)

PROVIDER_LIMIT_PER_MINUTE = 250
THREAD_TIMEOUT = CALL_TIMEOUT + 5  # seconds; the SDK call's own timeout plus slack

# Fallback rejected-token detection: a dead token may come back as a plain GrowwAPIException whose code is not
# one the wrapper recognises. After this many in a row, the session drops its client and logs in again on the
# next call (bounded by the session's own spacing and caps).
SUSPECT_TOKEN_AFTER = 3
_PLAIN_SDK_ERROR = "GrowwAPIException"


def _parse_time(ts) -> dt.datetime:
    """Naive ISO text is IST; epoch seconds are accepted too."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return dt.datetime.fromtimestamp(ts, IST)
    t = dt.datetime.fromisoformat(ts)
    return t.replace(tzinfo=IST) if t.tzinfo is None else t.astimezone(IST)


def _num(x) -> float:
    if isinstance(x, bool):
        raise TypeError("bool")
    f = float(x)
    if not math.isfinite(f):
        raise ValueError("not finite")
    return f


def _bars(rows, day: date) -> list[Bar]:
    seen: dict[dt.datetime, Bar] = {}
    in_window = 0
    for row in rows or []:
        try:
            t = _parse_time(row[0]).replace(second=0, microsecond=0)
        except (KeyError, TypeError, IndexError, ValueError, OverflowError, OSError):
            continue
        if t.date() != day or not (OPEN <= t.time() < CLOSE):
            continue
        in_window += 1
        if t in seen:
            continue
        try:
            o, h, l, c = (_num(x) for x in (row[1], row[2], row[3], row[4]))
            v = row[5]
            v = 0 if v is None else _num(v)
        except (KeyError, TypeError, IndexError, ValueError):
            continue
        seen[t] = Bar(t, o, h, l, c, int(v) if float(v).is_integer() else v)
    if rows and not in_window:
        log.warning("candle times outside session; check the timestamp format")
    return [seen[t] for t in sorted(seen)]


class GrowwProvider:
    def __init__(self, session: GrowwSession, limiter: RateLimiter, clock: Clock,
                 call_timeout: float = THREAD_TIMEOUT) -> None:
        self._session = session
        self._limiter = limiter
        self._clock = clock
        self._call_timeout = call_timeout
        self._plain_errors = 0

    def __repr__(self) -> str:
        return "GrowwProvider()"

    async def _call(self, method: str, *args):
        client = await self._session.client()  # NotLoggedIn propagates; no SDK call is made
        await self._limiter.acquire()
        try:
            result = await asyncio.wait_for(asyncio.to_thread(getattr(client, method), *args),
                                            timeout=self._call_timeout)
        except TokenRejected:
            err = ProviderUnavailable("TokenRejected")
        except ProviderUnavailable as e:
            err = ProviderUnavailable(str(e))
        except Exception as e:  # TimeoutError included
            err = ProviderUnavailable(type(e).__name__)
        else:
            self._plain_errors = 0
            return result
        self._after_error(str(err))
        raise err

    def _after_error(self, kind: str) -> None:
        if kind == "TokenRejected":
            self._plain_errors = 0
            self._session.on_rejected()
        elif kind == _PLAIN_SDK_ERROR:
            self._plain_errors += 1
            if self._plain_errors >= SUSPECT_TOKEN_AFTER:
                self._plain_errors = 0
                self._session.on_rejected()

    async def get_ltp(self, symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for i in range(0, len(symbols), MAX_LTP_SYMBOLS):
            out.update(await self._call("ltp", symbols[i:i + MAX_LTP_SYMBOLS]))
        return out

    async def get_quote(self, symbol: str) -> Quote:
        q = await self._call("quote", symbol)
        try:
            last = float(q["last_price"])
            ohlc = q["ohlc"]
            change = q.get("day_change")
            prev_close = round(last - float(change), 2) if change is not None else float(ohlc["close"])
            ms = q.get("last_trade_time")
            at = (dt.datetime.fromtimestamp(ms / 1000, IST) if ms is not None
                  else self._clock.now().astimezone(IST))
            return Quote(symbol=symbol, ltp=last, open=float(ohlc["open"]), high=float(ohlc["high"]),
                         low=float(ohlc["low"]), prev_close=prev_close, at=at)
        except Exception as e:
            err = ProviderUnavailable(type(e).__name__)
        raise err

    async def get_intraday_candles(self, symbol: str, day: date, interval_minutes: int = 1) -> list[Bar]:
        if interval_minutes != 1:
            raise ValueError("only 1-minute candles are supported")
        rows = await self._call("candles", symbol, day)
        try:
            return _bars(rows, day)
        except Exception as e:
            err = ProviderUnavailable(type(e).__name__)
        raise err
