"""GrowwProvider: the MarketDataProvider over the Groww session, the shared rate limiter and a worker thread.

Every call: get the logged-in client from the session, take a limiter slot, run the SDK call in a thread.
Only backend exception types are named here; SDK errors were already translated inside the client wrapper.
"""
import asyncio
import datetime as dt
from datetime import date

from backend.clock import Clock
from backend.market.groww_client import MAX_LTP_SYMBOLS
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.provider import ProviderUnavailable, Quote, TokenRejected
from engine.core import CLOSE, IST, OPEN, Bar

PROVIDER_LIMIT_PER_MINUTE = 250


def _parse_time(ts) -> dt.datetime:
    """Naive ISO text is IST; epoch seconds are accepted too."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return dt.datetime.fromtimestamp(ts, IST)
    t = dt.datetime.fromisoformat(ts)
    return t.replace(tzinfo=IST) if t.tzinfo is None else t.astimezone(IST)


def _bars(rows, day: date) -> list[Bar]:
    seen: dict[dt.datetime, Bar] = {}
    for row in rows or []:
        try:
            t = _parse_time(row[0]).replace(second=0, microsecond=0)
            o, h, l, c, v = row[1], row[2], row[3], row[4], row[5]
        except (TypeError, ValueError, IndexError, OverflowError, OSError):
            continue
        if t.date() != day or not (OPEN <= t.time() < CLOSE) or t in seen:
            continue
        if any(x is None for x in (o, h, l, c)):
            continue
        seen[t] = Bar(t, o, h, l, c, v if v is not None else 0)
    return [seen[t] for t in sorted(seen)]


class GrowwProvider:
    def __init__(self, session: GrowwSession, limiter: RateLimiter, clock: Clock) -> None:
        self._session = session
        self._limiter = limiter
        self._clock = clock

    def __repr__(self) -> str:
        return "GrowwProvider()"

    async def _call(self, method: str, *args):
        client = await self._session.client()  # NotLoggedIn propagates; no SDK call is made
        await self._limiter.acquire()
        try:
            return await asyncio.to_thread(getattr(client, method), *args)
        except TokenRejected:
            self._session.on_rejected()
            raise ProviderUnavailable("TokenRejected") from None
        except ProviderUnavailable:
            raise
        except Exception as e:
            raise ProviderUnavailable(type(e).__name__) from None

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
            raise ProviderUnavailable(type(e).__name__) from None

    async def get_intraday_candles(self, symbol: str, day: date, interval_minutes: int = 1) -> list[Bar]:
        if interval_minutes != 1:
            raise ValueError("only 1-minute candles are supported")
        return _bars(await self._call("candles", symbol, day), day)
