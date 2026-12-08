"""LiveFeed: the Groww live price feed in polling mode (Decision 4).

The feed is subscribed without a callback and read with `get_ltp()` from the event loop. Every sync call into
the client or the feed runs in a worker thread, bounded by a timeout. A symbol is fresh if its tick is at most
FRESH old and newer than the last one returned; anything not fresh is left to batch-LTP polling, so a silent or
dropped feed degrades symbol by symbol.

During market hours a broken, never-started or silent feed is rebuilt on the BACKOFF schedule (reset after
fresh data). At most one feed object is alive at a time. Failures are logged as a type name only.
"""
import asyncio
import datetime as dt
import logging
import math
from collections.abc import Callable
from datetime import timedelta

from backend.clock import Clock
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.provider import ProviderUnavailable, TokenRejected
from engine.core import IST

log = logging.getLogger(__name__)

FRESH = timedelta(seconds=10)
BACKOFF = (1, 2, 4, 8, 15)  # minutes between rebuild attempts; reset after fresh data
MAX_SUBSCRIPTIONS = 1000
FEED_CALL_TIMEOUT = 20  # seconds, for every sync call into the client or the feed
UNSUBSCRIBE_TIMEOUT = 10  # seconds, for the best-effort unsubscribe before a feed is dropped
LOOKUP_RETRY = timedelta(minutes=1)  # a failed token lookup is retried by universe changes no sooner than this

EXCHANGE = "NSE"
SEGMENT = "CASH"


class _Stopped(Exception):
    """stop() ran while a start was in flight; the start is abandoned."""


def _kind(e: BaseException) -> str:
    """The exception's type name, never its message."""
    return type(e).__name__


def _number(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    f = float(x)
    return f if math.isfinite(f) else None


def _instrument(token: str) -> dict:
    return {"exchange": EXCHANGE, "segment": SEGMENT, "exchange_token": token}


class LiveFeed:
    def __init__(self, session: GrowwSession, limiter: RateLimiter, clock: Clock,
                 symbols: Callable[[], list[str]], call_timeout: float = FEED_CALL_TIMEOUT) -> None:
        self._session = session
        self._limiter = limiter
        self._clock = clock
        self._symbols = symbols
        self._call_timeout = call_timeout
        self._lock = asyncio.Lock()  # serialises start and maintain; stop() does not wait for it
        self._gen = 0  # bumped by stop(); a start that sees it change abandons its feed
        self._tokens: dict[str, str] = {}  # symbol -> exchange token, kept across rebuilds
        self._lookup_failed: dict[str, dt.datetime] = {}
        self._feed = None  # the one live PricesOnlyFeed, or None
        self._subscribed: dict[str, str] = {}  # symbol -> token on the live feed
        self._by_token: dict[str, str] = {}
        self._broken = False
        self._last_seen: dict[str, dt.datetime] = {}  # symbol -> tick time last returned
        self._last_data_at: dt.datetime | None = None
        self._anchor: dt.datetime | None = None  # last start attempt or fresh data; None = attempt now
        self._step = 0

    def __repr__(self) -> str:
        return f"LiveFeed(connected={self.connected})"

    # -- status ----------------------------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._feed is not None and not self._broken

    @property
    def last_data_at(self) -> dt.datetime | None:
        return self._last_data_at

    def status(self) -> dict:
        return {"connected": self.connected,
                "last_data_at": self._last_data_at.isoformat() if self._last_data_at else None}

    # -- helpers ---------------------------------------------------------------------------------------------

    def _now(self) -> dt.datetime:
        return self._clock.now().astimezone(IST)

    async def _call(self, fn, *args, timeout: float | None = None):
        t = self._call_timeout if timeout is None else timeout
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=t)

    def _wanted(self) -> list[str]:
        return list(dict.fromkeys(self._symbols()))

    async def _token(self, client, symbol: str) -> str | None:
        """The cached token, or one limiter slot and a lookup. A failed lookup skips the symbol; a rejected
        access token aborts."""
        if symbol in self._tokens:
            return self._tokens[symbol]
        await self._limiter.acquire()
        try:
            tok = str(await self._call(client.exchange_token, symbol))
        except TokenRejected:
            self._session.on_rejected()
            raise
        except Exception as e:
            log.warning("live feed: token lookup failed (%s)", _kind(e))
            self._lookup_failed[symbol] = self._now()
            return None
        self._lookup_failed.pop(symbol, None)
        self._tokens[symbol] = tok
        return tok

    def _set_subscribed(self, subscribed: dict[str, str]) -> None:
        self._subscribed = subscribed
        self._by_token = {t: s for s, t in subscribed.items()}

    async def _drop(self) -> None:
        """Best-effort unsubscribe of everything, then forget the feed object."""
        feed, subscribed = self._feed, self._subscribed
        self._feed = None
        self._broken = False
        self._set_subscribed({})
        if feed is not None and subscribed:
            try:
                await self._call(feed.unsubscribe_ltp, [_instrument(t) for t in subscribed.values()],
                                 timeout=min(UNSUBSCRIBE_TIMEOUT, self._call_timeout))
            except Exception as e:
                log.warning("live feed: unsubscribe failed (%s)", _kind(e))

    # -- start / stop ----------------------------------------------------------------------------------------

    async def start(self) -> None:
        async with self._lock:
            await self._start()

    async def _start(self) -> None:
        self._anchor = self._now()
        wanted = self._wanted()
        if len(wanted) > MAX_SUBSCRIPTIONS:
            raise ValueError(f"at most {MAX_SUBSCRIPTIONS} live feed subscriptions")
        gen = self._gen
        await self._drop()  # the old feed goes before a new one is built
        try:
            client = await self._session.client()
            tokens: dict[str, str] = {}
            for s in wanted:
                tok = await self._token(client, s)
                if self._gen != gen:
                    raise _Stopped
                if tok is not None:
                    tokens[s] = tok
            await self._limiter.acquire()
            if self._gen != gen:
                raise _Stopped
            try:
                feed = await self._call(client.make_feed)
            except TokenRejected:
                self._session.on_rejected()
                raise
            if self._gen != gen:
                raise _Stopped
            if tokens:
                await self._call(feed.subscribe_ltp, [_instrument(t) for t in tokens.values()])
                if self._gen != gen:
                    try:
                        await self._call(feed.unsubscribe_ltp, [_instrument(t) for t in tokens.values()],
                                         timeout=min(UNSUBSCRIBE_TIMEOUT, self._call_timeout))
                    except Exception as e:
                        log.warning("live feed: unsubscribe failed (%s)", _kind(e))
                    raise _Stopped
        except _Stopped:
            return
        self._feed = feed
        self._broken = False
        self._set_subscribed(tokens)

    async def stop(self) -> None:
        """Unsubscribes (best effort) and drops the feed. Idempotent; maintain() may start again later."""
        self._gen += 1
        self._anchor = None
        self._step = 0
        await self._drop()

    # -- reading ---------------------------------------------------------------------------------------------

    async def snapshot(self) -> dict[str, tuple[float, dt.datetime]]:
        feed = self._feed
        if feed is None or self._broken:
            return {}
        try:
            data = await self._call(feed.get_ltp)
        except Exception as e:
            if self._feed is feed:
                self._broken = True
            log.warning("live feed: read failed (%s)", _kind(e))
            return {}
        now = self._now()
        out: dict[str, tuple[float, dt.datetime]] = {}
        try:
            rows = data["ltp"][EXCHANGE][SEGMENT]
            items = list(rows.items())
        except (KeyError, TypeError, AttributeError, IndexError):
            return {}
        for key, row in items:
            symbol = self._by_token.get(str(key))
            if symbol is None or not isinstance(row, dict):
                continue
            price, ts = _number(row.get("ltp")), _number(row.get("tsInMillis"))
            if price is None or ts is None:
                continue
            try:
                at = dt.datetime.fromtimestamp(ts / 1000.0, IST)
            except (OverflowError, OSError, ValueError):
                continue
            if abs(now - at) > FRESH:
                continue
            last = self._last_seen.get(symbol)
            if last is not None and at <= last:
                continue
            self._last_seen[symbol] = at
            out[symbol] = (price, at)
        if out:
            self._last_data_at = now
            self._anchor = now
            self._step = 0
        return out

    # -- upkeep ----------------------------------------------------------------------------------------------

    async def maintain(self, market_open: bool) -> None:
        async with self._lock:
            if self.connected:
                await self._resync()
            if not market_open:
                self._anchor = None  # the next session starts with an immediate attempt and the first step
                self._step = 0
                return
            if not self._symbols():
                return
            now = self._now()
            if self._anchor is not None:
                if now - self._anchor < self._wait():
                    return
                self._step = min(self._step + 1, len(BACKOFF) - 1)
            try:
                await self._start()
            except Exception as e:
                log.warning("live feed: start failed (%s)", _kind(e))

    def _wait(self) -> timedelta:
        return timedelta(minutes=BACKOFF[self._step])

    async def _resync(self) -> None:
        """Subscribes the symbols added to the universe and unsubscribes the removed ones."""
        wanted = self._wanted()
        keep = set(wanted)
        removed = [s for s in self._subscribed if s not in keep]
        now = self._now()
        added = [s for s in wanted if s not in self._subscribed
                 and (s in self._tokens or now - self._lookup_failed.get(s, now - LOOKUP_RETRY) >= LOOKUP_RETRY)]
        room = MAX_SUBSCRIPTIONS - (len(self._subscribed) - len(removed))
        if len(added) > room:
            log.warning("live feed: universe above %d symbols; the rest stay on polling", MAX_SUBSCRIPTIONS)
            added = added[:max(room, 0)]
        feed = self._feed
        new: dict[str, str] = {}
        if added:
            try:
                client = (await self._session.client()) if any(s not in self._tokens for s in added) else None
                for s in added:
                    tok = self._tokens.get(s) if client is None else await self._token(client, s)
                    if tok is not None:
                        new[s] = tok
            except Exception as e:  # login trouble leaves the running feed alone; lookups are retried later
                log.warning("live feed: token lookup failed (%s)", _kind(e))
        try:
            if removed and self._feed is feed:
                await self._call(feed.unsubscribe_ltp, [_instrument(self._subscribed[s]) for s in removed])
                gone = set(removed)
                self._set_subscribed({s: t for s, t in self._subscribed.items() if s not in gone})
            if new and self._feed is feed:
                await self._call(feed.subscribe_ltp, [_instrument(t) for t in new.values()])
                self._set_subscribed({**self._subscribed, **new})
        except Exception as e:
            if self._feed is feed:
                self._broken = True
            log.warning("live feed: resubscribe failed (%s)", _kind(e))
