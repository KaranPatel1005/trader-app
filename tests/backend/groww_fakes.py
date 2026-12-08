"""Shared fakes for the Groww SDK, session and limiter clock. Nothing here reaches Groww."""
import asyncio
import threading

from backend.clock import ManualClock
from backend.market.groww import GrowwProvider
from backend.market.groww_client import PricesOnlyClient
from backend.market.limiter import RateLimiter
from backend.market.provider import NotLoggedIn
from tests.helpers import ist


class FakeSDK:
    """Stands in for a logged-in GrowwAPI object. Records every call."""

    def __init__(self, ltp=None, quote=None, candles=None, fail: Exception | None = None,
                 block: threading.Event | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.threads: list[int] = []
        self._ltp = ltp
        self._quote = quote
        self._candles = candles
        self.fail = fail
        self._block = block

    def _rec(self, name, kw):
        self.calls.append((name, kw))
        self.threads.append(threading.get_ident())
        if self._block is not None:
            self._block.wait(5)
        if self.fail is not None:
            raise self.fail

    def get_ltp(self, **kw):
        self._rec("get_ltp", kw)
        if self._ltp is not None:
            return self._ltp(kw) if callable(self._ltp) else self._ltp
        return {s: 100.0 + i for i, s in enumerate(kw["exchange_trading_symbols"])}

    def get_quote(self, **kw):
        self._rec("get_quote", kw)
        return self._quote

    def get_historical_candles(self, **kw):
        self._rec("get_historical_candles", kw)
        return {"candles": self._candles or []}

    def get_instrument_by_exchange_and_trading_symbol(self, **kw):
        self._rec("get_instrument_by_exchange_and_trading_symbol", kw)
        return {"exchange_token": 2885, "trading_symbol": kw["trading_symbol"]}


class FakeSession:
    def __init__(self, sdk: FakeSDK | None = None, not_logged_in: bool = False):
        self._client = PricesOnlyClient(sdk) if sdk is not None else None
        self._not_logged_in = not_logged_in
        self.rejected = 0

    async def client(self):
        if self._not_logged_in:
            raise NotLoggedIn("Price feed not logged in")
        return self._client

    def on_rejected(self):
        self.rejected += 1


class FakeTime:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    async def sleep(self, s):
        self.t += s


def provider(sdk=None, not_logged_in=False, now=None, **kw):
    session = FakeSession(sdk, not_logged_in)
    ft = FakeTime()
    lim = RateLimiter(now=ft.now, sleep=ft.sleep)
    clock = ManualClock(now or ist("2026-12-08 10:00"))
    return GrowwProvider(session, lim, clock, **kw), session, lim


class FakeGrowwFeed:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def subscribe_ltp(self, instruments):
        self.calls.append(("subscribe_ltp", instruments))
        if self.fail:
            raise self.fail
        return {}

    def get_ltp(self):
        self.calls.append(("get_ltp", None))
        return {"ltp": {"NSE": {"CASH": {"2885": {"tsInMillis": 1, "ltp": 1.0}}}}}

    def unsubscribe_ltp(self, instruments):
        self.calls.append(("unsubscribe_ltp", instruments))
        return {}


class FakeSocket:
    def __init__(self, fail=None):
        self.closed = 0
        self.fail = fail

    async def close(self):
        self.closed += 1
        if self.fail:
            raise self.fail


class FakeNats:
    """Like growwapi's NatsClient: an event loop running forever on a daemon thread, and a socket."""

    def __init__(self, fail=None):
        self._socket = FakeSocket(fail)
        self._loop = asyncio.new_event_loop()
        self.consume_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self.consume_thread.start()
