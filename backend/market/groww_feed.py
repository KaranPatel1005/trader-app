"""LiveFeed: the Groww live price feed in polling mode (Decision 4).

The feed is subscribed without a callback and read with `get_ltp()` from the event loop. Every sync call into
the client or the feed runs in a worker thread, bounded by a timeout. Calls into a feed object are serialised by
one lock, so a read never runs while a subscribe or unsubscribe changes the SDK's topic dict. A symbol is fresh if
its tick is at most FRESH old and newer than the last one returned. Anything not fresh is left to batch-LTP
polling, so a silent or dropped feed degrades symbol by symbol.

During market hours a broken, never-started or silent feed is rebuilt on the BACKOFF schedule (reset after
fresh data). At market close the feed is dropped. At most one feed object is alive at a time, and every feed
that is dropped or thrown away is unsubscribed (best effort) and closed exactly once. Failures are logged as a
type name only.
"""
import asyncio
import datetime as dt
import logging
import math
import threading
from collections.abc import Callable
from datetime import timedelta

from backend.clock import Clock
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.provider import TokenRejected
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


class _Closed(Exception):
    """The feed was disposed of before this call got its turn."""


class _Conn:
    """One feed object and what is subscribed on it."""

    __slots__ = ("feed", "subscribed", "broken", "closed")

    def __init__(self, feed) -> None:
        self.feed = feed
        self.subscribed: dict[str, str] = {}  # symbol -> exchange token
        self.broken = False
        self.closed = False


def _kind(e: BaseException) -> str:
    """The exception's type name, never its message."""
    return type(e).__name__


def _number(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    f = float(x)
    return f if math.isfinite(f) else None


def _instruments(tokens) -> list[dict]:
    return [{"exchange": EXCHANGE, "segment": SEGMENT, "exchange_token": t} for t in tokens]


def _close_quietly(feed) -> None:
    try:
        feed.close()
    except Exception as e:
        log.warning("live feed: close failed (%s)", _kind(e))


class LiveFeed:
    def __init__(self, session: GrowwSession, limiter: RateLimiter, clock: Clock,
                 symbols: Callable[[], list[str]], call_timeout: float = FEED_CALL_TIMEOUT) -> None:
        self._session = session
        self._limiter = limiter
        self._clock = clock
        self._symbols = symbols
        self._call_timeout = call_timeout
        self._lock = asyncio.Lock()  # serialises start and maintain; stop() does not wait for it
        self._io = asyncio.Lock()  # serialises every call into a feed object; held for one call (or a disposal)
        self._gen = 0  # bumped by stop(); a start that sees it change throws its feed away
        self._tokens: dict[str, str] = {}  # symbol -> exchange token, kept across rebuilds
        self._lookup_failed: dict[str, dt.datetime] = {}
        self._stuck: threading.Event | None = None  # set when a timed-out lookup's thread finally returns
        self._conn: _Conn | None = None  # the one live feed
        self._last_seen: dict[str, dt.datetime] = {}  # symbol -> tick time last returned
        self._last_data_at: dt.datetime | None = None
        self._anchor: dt.datetime | None = None  # last start attempt or fresh data; None = attempt now
        self._step = 0
        self._cap_warned = False

    def __repr__(self) -> str:
        return f"LiveFeed(connected={self.connected})"

    # -- status ----------------------------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._conn is not None and not self._conn.broken

    @property
    def last_data_at(self) -> dt.datetime | None:
        return self._last_data_at

    def status(self) -> dict:
        return {"connected": self.connected,
                "last_data_at": self._last_data_at.isoformat() if self._last_data_at else None}

    # -- calls -----------------------------------------------------------------------------------------------

    def _now(self) -> dt.datetime:
        return self._clock.now().astimezone(IST)

    async def _call(self, fn, *args, timeout: float | None = None):
        t = self._call_timeout if timeout is None else timeout
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=t)

    async def _feed_call(self, conn: _Conn, name: str, *args):
        async with self._io:
            if conn.closed:
                raise _Closed
            return await self._call(getattr(conn.feed, name), *args)

    async def _dispose(self, conn: _Conn) -> None:
        """Best-effort unsubscribe of everything on the feed, then close it. Once per feed. In a task that is
        being cancelled, or cancelled before the close began, the close runs in a worker thread that is not
        awaited, and the cancel goes through."""
        if conn.closed:
            return
        conn.closed = True
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            # Cancelled (kill switch, shutdown) mid-start: no unsubscribe, close it off the loop and return
            # now, so the cancel is never held up by up to 30 s of best-effort calls.
            asyncio.get_running_loop().run_in_executor(None, _close_quietly, conn.feed)
            return
        closing = False
        try:
            async with self._io:
                tokens = list(conn.subscribed.values())
                if tokens:
                    try:
                        await self._call(conn.feed.unsubscribe_ltp, _instruments(tokens),
                                         timeout=min(UNSUBSCRIBE_TIMEOUT, self._call_timeout))
                    except Exception as e:
                        log.warning("live feed: unsubscribe failed (%s)", _kind(e))
                closing = True  # from here the close runs in its own thread, even if we stop waiting for it
                try:
                    await self._call(conn.feed.close)
                except Exception as e:
                    log.warning("live feed: close failed (%s)", _kind(e))
        except asyncio.CancelledError:
            # Cancelled (kill switch, shutdown) before the close began: close it off the loop, unawaited, so
            # the feed is never left open and the cancel still goes through.
            if not closing:
                asyncio.get_running_loop().run_in_executor(None, _close_quietly, conn.feed)
            raise

    async def _drop(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            await self._dispose(conn)

    async def _build_feed(self, client):
        """make_feed in a worker thread. If the caller gives up first (timeout, cancel), a feed that is built
        later is closed in its thread instead of being lost with its socket open."""
        guard = threading.Lock()
        state = {"gave_up": False, "feed": None}

        def build():
            feed = client.make_feed()
            with guard:
                if not state["gave_up"]:
                    state["feed"] = feed
                    return feed
            _close_quietly(feed)
            return None

        try:
            return await self._call(build)
        except BaseException:
            with guard:
                state["gave_up"] = True
                late, state["feed"] = state["feed"], None
            if late is not None:  # built just as we gave up: close it off the event loop
                asyncio.get_running_loop().run_in_executor(None, _close_quietly, late)
            raise

    async def _resolve(self, client, symbols: list[str]) -> dict[str, str]:
        """Tokens for the symbols: cached, or one limiter slot and a lookup each. A failed lookup skips the
        symbol (one warning for the batch); a rejected access token aborts.

        The SDK's first lookup downloads the instrument list with no timeout, and every lookup retries that
        download while it has not loaded. So a timed-out lookup, or any failure while nothing is cached yet,
        stops the batch: the rest are marked failed (retried after LOOKUP_RETRY or on the next rebuild).
        While a timed-out lookup's thread is still running, no new lookup starts, so at most one thread is
        ever stuck in that download."""
        out: dict[str, str] = {}
        failed: list[str] = []
        for i, s in enumerate(symbols):
            if s in self._tokens:
                out[s] = self._tokens[s]
                continue
            if self._stuck is not None and not self._stuck.is_set():
                failed.append("lookup still hung")
                self._skip_lookups(symbols[i:])
                break
            await self._limiter.acquire()
            done = threading.Event()

            def lookup(symbol=s, done=done):
                try:
                    return client.exchange_token(symbol)
                finally:
                    done.set()
            try:
                tok = str(await self._call(lookup))
            except asyncio.CancelledError:
                if not done.is_set():  # the thread is still in the lookup: no second one until it returns
                    self._stuck = done
                raise
            except TokenRejected:
                self._session.on_rejected()
                raise
            except Exception as e:
                failed.append(_kind(e))
                self._lookup_failed[s] = self._now()
                if isinstance(e, TimeoutError):
                    self._stuck = done
                if isinstance(e, TimeoutError) or not self._tokens:
                    self._skip_lookups(symbols[i + 1:])
                    break
                continue
            self._lookup_failed.pop(s, None)
            self._tokens[s] = out[s] = tok
        if failed:
            log.warning("live feed: %d token lookups failed (%s)", len(failed), failed[-1])
        return out

    def _skip_lookups(self, symbols: list[str]) -> None:
        now = self._now()
        for s in symbols:
            if s not in self._tokens:
                self._lookup_failed[s] = now

    def _capped(self, wanted: list[str]) -> list[str]:
        if len(wanted) <= MAX_SUBSCRIPTIONS:
            self._cap_warned = False
            return wanted
        if not self._cap_warned:
            self._cap_warned = True
            log.warning("live feed: universe above %d symbols; the rest stay on polling", MAX_SUBSCRIPTIONS)
        return wanted[:MAX_SUBSCRIPTIONS]

    # -- start / stop ----------------------------------------------------------------------------------------

    async def start(self) -> None:
        async with self._lock:
            await self._start(cap=False)

    async def _start(self, cap: bool) -> None:
        self._anchor = self._now()
        wanted = list(dict.fromkeys(self._symbols()))
        if len(wanted) > MAX_SUBSCRIPTIONS and not cap:
            raise ValueError(f"at most {MAX_SUBSCRIPTIONS} live feed subscriptions")
        wanted = self._capped(wanted)
        gen = self._gen
        await self._drop()  # the old feed goes before a new one is built
        client = await self._session.client()
        tokens = await self._resolve(client, wanted)
        if self._gen != gen:
            return
        if wanted and not tokens:
            log.warning("live feed: no exchange tokens; not starting")
            return
        await self._limiter.acquire()
        if self._gen != gen:
            return
        try:
            feed = await self._build_feed(client)
        except TokenRejected:
            self._session.on_rejected()
            raise
        conn = _Conn(feed)
        try:
            if self._gen != gen:
                raise _Stopped
            if tokens:
                conn.subscribed = dict(tokens)  # set first, so a failed subscribe is still unsubscribed
                await self._feed_call(conn, "subscribe_ltp", _instruments(tokens.values()))
            if self._gen != gen:
                raise _Stopped
        except _Stopped:
            await self._dispose(conn)
            return
        except BaseException:
            await self._dispose(conn)
            raise
        self._conn = conn

    async def stop(self) -> None:
        """Unsubscribes (best effort), closes and drops the feed. Idempotent; maintain() may start again."""
        self._gen += 1
        self._anchor = None
        self._step = 0
        await self._drop()

    # -- reading ---------------------------------------------------------------------------------------------

    async def snapshot(self) -> dict[str, tuple[float, dt.datetime]]:
        conn = self._conn
        if conn is None or conn.broken:
            return {}
        try:
            data = await self._feed_call(conn, "get_ltp")
        except _Closed:
            return {}
        except Exception as e:
            conn.broken = True
            log.warning("live feed: read failed (%s)", _kind(e))
            return {}
        if self._conn is not conn:
            return {}
        by_token = {t: s for s, t in conn.subscribed.items()}
        now = self._now()
        out: dict[str, tuple[float, dt.datetime]] = {}
        try:
            items = list(data["ltp"][EXCHANGE][SEGMENT].items())
        except (KeyError, TypeError, AttributeError, IndexError):
            return {}
        for key, row in items:
            symbol = by_token.get(str(key))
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
            if not market_open:
                await self._drop()  # not kept subscribed overnight; the next session's first tick starts it
                self._anchor = None
                self._step = 0
                return
            gen = self._gen
            if self.connected:
                await self._resync()
            if self._gen != gen:  # stopped meanwhile: do not start again on this step
                return
            if not self._symbols():
                return
            now = self._now()
            if self._anchor is not None:
                if now - self._anchor < timedelta(minutes=BACKOFF[self._step]):
                    return
                self._step = min(self._step + 1, len(BACKOFF) - 1)
            try:
                await self._start(cap=True)
            except Exception as e:
                log.warning("live feed: start failed (%s)", _kind(e))

    async def _resync(self) -> None:
        """Subscribes the symbols added to the universe and unsubscribes the removed ones. If the feed is
        dropped meanwhile (stop), the changes go to the captured feed only, which is then disposed of."""
        conn = self._conn
        wanted = self._capped(list(dict.fromkeys(self._symbols())))
        keep = set(wanted)
        removed = [s for s in conn.subscribed if s not in keep]
        now = self._now()
        added = [s for s in wanted if s not in conn.subscribed
                 and (s in self._tokens or now - self._lookup_failed.get(s, now - LOOKUP_RETRY) >= LOOKUP_RETRY)]
        new: dict[str, str] = {}
        if added:
            try:
                client = (await self._session.client()) if any(s not in self._tokens for s in added) else None
                new = ({s: self._tokens[s] for s in added} if client is None
                       else await self._resolve(client, added))
            except Exception as e:  # login trouble leaves the running feed alone; lookups are retried later
                log.warning("live feed: token lookup failed (%s)", _kind(e))
        try:
            if removed and self._conn is conn:
                await self._feed_call(conn, "unsubscribe_ltp", _instruments(conn.subscribed[s] for s in removed))
                for s in removed:
                    conn.subscribed.pop(s, None)
            if new and self._conn is conn:
                conn.subscribed.update(new)  # first, so a disposal unsubscribes them even if this call fails
                await self._feed_call(conn, "subscribe_ltp", _instruments(new.values()))
        except _Closed:
            pass
        except Exception as e:
            conn.broken = True
            log.warning("live feed: resubscribe failed (%s)", _kind(e))
        if self._conn is not conn:
            await self._dispose(conn)
