"""LiveFeed: the Groww live feed in polling mode. A fake client with fake feeds and scripted get_ltp payloads
stands in for the SDK; nothing reaches Groww."""
import asyncio
import datetime as dt
import logging
import threading

import pytest

from backend.clock import ManualClock
from backend.market.groww_feed import BACKOFF, FRESH, MAX_SUBSCRIPTIONS, LiveFeed
from backend.market.provider import NotLoggedIn, ProviderUnavailable, TokenRejected
from engine.core import IST
from tests.helpers import ist

T0 = ist("2026-12-08 10:00")
TOKENS = {"RELIANCE": 2885, "TCS": 11536, "INFY": 1594, "X": 7, "Y": 8}

def ms(t: dt.datetime) -> float:
    return t.timestamp() * 1000.0


def inst(tok: str) -> dict:
    return {"exchange": "NSE", "segment": "CASH", "exchange_token": tok}


def payload(entries: dict) -> dict:
    return {"ltp": {"NSE": {"CASH": entries}}}


class FeedRecord:
    """What one fake feed saw. Kept by the fake client, so the feed object itself can be garbage collected."""

    def __init__(self):
        self.subscribed: list[str] = []
        self.sub_calls: list[list[dict]] = []
        self.unsub_calls: list[list[dict]] = []
        self.threads: set[int] = set()
        self.closed = 0
        self.active = 0
        self.max_active = 0


class FakeFeed:
    def __init__(self, client: "FakeClient", rec: FeedRecord):
        self.client = client
        self.rec = rec
        self._guard = threading.Lock()

    def _enter(self):
        with self._guard:
            self.rec.threads.add(threading.get_ident())
            self.rec.active += 1
            self.rec.max_active = max(self.rec.max_active, self.rec.active)

    def _leave(self):
        with self._guard:
            self.rec.active -= 1

    def subscribe_ltp(self, instruments):
        self._enter()
        try:
            self.rec.sub_calls.append(list(instruments))
            self.rec.subscribed += [i["exchange_token"] for i in instruments]
            if self.client.sub_gate is not None:
                self.client.sub_started.set()
                self.client.sub_gate.wait(5)
        finally:
            self._leave()

    def unsubscribe_ltp(self, instruments):
        self._enter()
        try:
            self.rec.unsub_calls.append(list(instruments))
            gone = {i["exchange_token"] for i in instruments}
            self.rec.subscribed = [t for t in self.rec.subscribed if t not in gone]
            if self.client.unsub_fail is not None:
                raise self.client.unsub_fail
        finally:
            self._leave()

    def get_ltp(self):
        self._enter()
        try:
            p = self.client.payload
            if isinstance(p, Exception):
                raise type(p)(*p.args)  # a fresh error each time, so no traceback keeps an old feed referenced
            return p() if callable(p) else p
        finally:
            self._leave()

    def close(self):
        self.rec.closed += 1
        if self.client.close_fail is not None:
            raise self.client.close_fail


class FakeClient:
    def __init__(self, clock: ManualClock):
        self.clock = clock
        self.feeds: list[FeedRecord] = []
        self.built_at: list[dt.datetime] = []
        self.lookups: list[str] = []
        self.payload = payload({})
        self.make_fail: Exception | None = None
        self.make_gate: threading.Event | None = None
        self.sub_gate: threading.Event | None = None
        self.sub_started = threading.Event()
        self.unsub_fail: Exception | None = None
        self.close_fail: Exception | None = None
        self.lookup_fail: dict[str, Exception] = {}
        self.open_at_build = 0  # most feeds not yet closed when another was built

    def exchange_token(self, symbol):
        self.lookups.append(symbol)
        if symbol in self.lookup_fail:
            raise self.lookup_fail[symbol]
        return TOKENS.get(symbol, 1000 + len(self.lookups))

    def make_feed(self):
        self.open_at_build = max(self.open_at_build, sum(1 for r in self.feeds if not r.closed))
        self.built_at.append(self.clock.now())
        if self.make_fail is not None:
            raise self.make_fail
        if self.make_gate is not None:
            self.make_gate.wait(5)
        rec = FeedRecord()
        self.feeds.append(rec)
        return FakeFeed(self, rec)

    def check_closed(self, current_open: bool) -> None:
        """Every feed but the current one was closed exactly once; the current one not at all."""
        old = self.feeds[:-1] if current_open else self.feeds
        assert [r.closed for r in old] == [1] * len(old)
        if current_open:
            assert self.feeds[-1].closed == 0


class FakeSession:
    def __init__(self, client):
        self._client = client
        self.fail: Exception | None = None
        self.rejected = 0

    async def client(self):
        if self.fail is not None:
            raise self.fail
        return self._client

    def on_rejected(self):
        self.rejected += 1


class FakeLimiter:
    def __init__(self):
        self.acquired = 0

    async def acquire(self):
        self.acquired += 1


def make(symbols, **kw):
    clock = ManualClock(T0)
    client = FakeClient(clock)
    session = FakeSession(client)
    limiter = FakeLimiter()
    universe = list(symbols)
    live = LiveFeed(session, limiter, clock, lambda: list(universe), **kw)
    return live, client, session, limiter, clock, universe


async def test_start_subscribes_with_string_exchange_tokens():
    live, client, _, limiter, _, _ = make(["RELIANCE", "TCS"])
    await live.start()
    feed = client.feeds[0]
    assert feed.sub_calls == [[inst("2885"), inst("11536")]]
    assert all(isinstance(i["exchange_token"], str) for i in feed.sub_calls[0])
    assert limiter.acquired == 3  # one per lookup, one for the feed
    assert feed.threads and threading.get_ident() not in feed.threads
    assert live.connected is True
    # Tokens are cached across rebuilds: a second start looks nothing up again.
    await live.start()
    assert client.lookups == ["RELIANCE", "TCS"]
    assert limiter.acquired == 4
    assert client.feeds[0].unsub_calls == [[inst("2885"), inst("11536")]]
    assert client.open_at_build == 0
    client.check_closed(current_open=True)


async def test_snapshot_maps_tokens_and_drops_old_or_repeated():
    live, client, _, _, clock, _ = make(["RELIANCE", "TCS"])
    await live.start()
    fresh_t = clock.now() - dt.timedelta(seconds=2)
    client.payload = payload({"2885": {"tsInMillis": float(ms(fresh_t)), "ltp": 1419.1},
                              "11536": {"tsInMillis": int(ms(clock.now() - dt.timedelta(seconds=30))),
                                        "ltp": 3900}})
    snap = await live.snapshot()
    assert snap == {"RELIANCE": (1419.1, fresh_t)}
    price, at = snap["RELIANCE"]
    assert at.tzinfo is not None and at.utcoffset() == dt.timedelta(hours=5, minutes=30)
    assert live.last_data_at == clock.now()
    assert await live.snapshot() == {}  # same payload again: nothing newer
    # A newer tick with an integer price is taken.
    newer = clock.now() - dt.timedelta(seconds=1)
    client.payload = payload({"2885": {"tsInMillis": int(ms(newer)), "ltp": 1420}})
    assert await live.snapshot() == {"RELIANCE": (1420.0, newer)}
    # Exactly FRESH old is still fresh; older is not.
    clock.advance(1)
    edge = clock.now() - FRESH
    client.payload = payload({"11536": {"tsInMillis": ms(edge), "ltp": 3901.5}})
    assert await live.snapshot() == {"TCS": (3901.5, edge)}
    st = live.status()
    assert st == {"connected": True, "last_data_at": clock.now().isoformat()}


async def test_malformed_payload_keeps_good_entries():
    live, client, _, _, clock, _ = make(["RELIANCE", "TCS", "INFY"])
    await live.start()
    t = clock.now() - dt.timedelta(seconds=1)
    client.payload = payload({
        "2885": {"tsInMillis": ms(t), "ltp": 1419.1},
        "11536": {"tsInMillis": ms(t)},                       # no ltp
        "1594": {"tsInMillis": ms(t), "ltp": "abc"},          # non-numeric
        "7": {"tsInMillis": ms(t), "ltp": True},              # bool, and not subscribed
        "99": "junk",
    })
    assert await live.snapshot() == {"RELIANCE": (1419.1, t)}
    for bad in ({"tsInMillis": ms(t), "ltp": None}, {"tsInMillis": None, "ltp": 1.0},
                {"tsInMillis": True, "ltp": 1.0}, {"tsInMillis": ms(t), "ltp": float("nan")},
                {"tsInMillis": float("inf"), "ltp": 1.0}, {"tsInMillis": ms(t), "ltp": float("inf")},
                {"ltp": 1.0}, None, [1, 2]):
        client.payload = payload({"11536": bad})
        assert await live.snapshot() == {}
    for junk in (None, {}, {"ltp": None}, {"ltp": {"NSE": None}}, {"ltp": {"NSE": {"CASH": [1]}}}, "x"):
        client.payload = junk
        assert await live.snapshot() == {}
    assert live.connected is True  # malformed is not broken


async def test_exception_marks_broken_and_rebuilds_with_backoff(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, clock, _ = make(["RELIANCE"])
    await live.maintain(market_open=True)  # never started: first attempt immediately
    assert len(client.feeds) == 1
    client.payload = lambda: payload({"2885": {"tsInMillis": ms(clock.now()), "ltp": 100.0}})
    assert await live.snapshot()
    await live.maintain(market_open=True)
    assert len(client.feeds) == 1
    outage_start = clock.now()
    client.payload = ProviderUnavailable("ConnectionError: s3cr3t detail")
    for _ in range(30 * 60):  # a 30-minute outage, one tick a second
        clock.advance(1)
        assert await live.snapshot() == {}
        assert live.connected is False
        await live.maintain(market_open=True)
    rebuilds = [round((t - outage_start).total_seconds() / 60) for t in client.built_at[1:]]
    assert rebuilds == [1, 3, 7, 15, 30]
    assert len(client.feeds) == 6  # the first feed plus 5 rebuilt during the outage
    assert client.open_at_build == 0
    assert all(f.unsub_calls for f in client.feeds[:-1])
    client.check_closed(current_open=True)
    assert "s3cr3t" not in caplog.text and "ProviderUnavailable" in caplog.text
    # Fresh data resets the steps: the next silence rebuilds after BACKOFF[0] again.
    client.payload = lambda: payload({"2885": {"tsInMillis": ms(clock.now()), "ltp": 101.0}})
    clock.advance(1)
    assert await live.snapshot()
    await live.maintain(market_open=True)
    assert live.connected is True
    back = clock.now()
    client.payload = payload({})  # connected but silent
    while len(client.feeds) == 6:
        clock.advance(1)
        await live.snapshot()
        await live.maintain(market_open=True)
    assert client.built_at[-1] - back == dt.timedelta(minutes=BACKOFF[0])


async def test_never_started_and_failed_starts_follow_backoff(caplog):
    caplog.set_level(logging.WARNING)
    live, client, session, _, clock, _ = make(["RELIANCE"])
    session.fail = NotLoggedIn("Price feed not logged in")
    attempts = []
    orig = session.client

    async def counting():
        attempts.append(clock.now())
        return await orig()
    session.client = counting
    for _ in range(16 * 60):
        await live.maintain(market_open=True)
        clock.advance(1)
    mins = [round((t - T0).total_seconds() / 60) for t in attempts]
    assert mins == [0, 1, 3, 7, 15]
    assert "NotLoggedIn" in caplog.text and live.connected is False
    # Outside market hours nothing is attempted.
    n = len(attempts)
    for _ in range(60):
        clock.advance(60)
        await live.maintain(market_open=False)
    assert len(attempts) == n


async def test_make_feed_failure_and_timeout_count_as_failures(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, clock, _ = make(["RELIANCE"], call_timeout=0.05)
    client.make_fail = ProviderUnavailable("ConnectError")
    await live.maintain(market_open=True)
    assert live.connected is False and "ProviderUnavailable" in caplog.text
    client.make_fail = None
    gate = threading.Event()
    client.payload = lambda: gate.wait(2) or payload({})
    clock.advance(60)
    await live.maintain(market_open=True)
    assert live.connected is True
    assert await live.snapshot() == {}  # get_ltp hangs past the timeout
    gate.set()
    assert live.connected is False
    assert "TimeoutError" in caplog.text
    clock.advance(60)
    await live.maintain(market_open=True)  # the broken feed is unsubscribed and closed before the rebuild
    client.check_closed(current_open=True)


async def test_failed_lookup_skips_symbol_and_is_retried():
    live, client, session, _, clock, _ = make(["RELIANCE", "TCS"])
    client.lookup_fail["TCS"] = ProviderUnavailable("KeyError")
    await live.start()
    assert client.feeds[0].sub_calls == [[inst("2885")]]
    del client.lookup_fail["TCS"]
    clock.advance(60)
    await live.maintain(market_open=True)
    assert client.feeds[0].sub_calls[-1] == [inst("11536")]
    # A rejected token aborts the start and tells the session.
    live2, client2, session2, _, _, _ = make(["RELIANCE"])
    client2.lookup_fail["RELIANCE"] = TokenRejected()
    with pytest.raises(TokenRejected):
        await live2.start()
    assert session2.rejected == 1 and client2.feeds == []


async def test_universe_change_resubscribes_within_one_step():
    live, client, _, _, _, universe = make(["RELIANCE", "Y"])
    await live.start()
    feed = client.feeds[0]
    universe[:] = ["RELIANCE", "X"]
    await live.maintain(market_open=True)
    assert feed.sub_calls[-1] == [inst("7")]
    assert feed.unsub_calls == [[inst("8")]]
    assert sorted(feed.subscribed) == ["2885", "7"]
    assert len(client.feeds) == 1
    await live.maintain(market_open=True)
    assert len(feed.sub_calls) == 2 and len(feed.unsub_calls) == 1


async def test_stop_unsubscribes_and_drops():
    live, client, _, _, _, _ = make(["RELIANCE", "TCS"])
    await live.start()
    await live.stop()
    assert client.feeds[0].unsub_calls == [[inst("2885"), inst("11536")]]
    assert live.connected is False
    assert live.status() == {"connected": False, "last_data_at": None}
    assert await live.snapshot() == {}
    await live.stop()  # idempotent
    assert len(client.feeds[0].unsub_calls) == 1
    # Best effort: a failing unsubscribe still drops the feed.
    await live.start()
    client.unsub_fail = ProviderUnavailable("X")
    await live.stop()
    assert live.connected is False
    # After stop, maintain may start again (the kill switch was turned back on).
    client.check_closed(current_open=False)
    client.unsub_fail = None
    await live.maintain(market_open=True)
    assert live.connected is True and len(client.feeds) == 3
    client.check_closed(current_open=True)


async def test_stop_during_start_discards_the_new_feed():
    live, client, _, _, _, _ = make(["RELIANCE"])
    gate = threading.Event()
    orig = client.exchange_token

    def slow(symbol):
        gate.wait(2)
        return orig(symbol)
    client.exchange_token = slow
    task = asyncio.create_task(live.start())
    await asyncio.sleep(0.01)
    await live.stop()
    gate.set()
    await task
    assert live.connected is False
    assert all(not f.subscribed for f in client.feeds)
    client.check_closed(current_open=False)


async def test_refuses_more_than_1000_symbols():
    live, client, _, limiter, _, universe = make([f"S{i}" for i in range(MAX_SUBSCRIPTIONS + 1)])
    with pytest.raises(ValueError):
        await live.start()
    assert client.feeds == [] and limiter.acquired == 0
    universe[:] = universe[:MAX_SUBSCRIPTIONS]
    await live.start()
    assert len(client.feeds[0].sub_calls[0]) == MAX_SUBSCRIPTIONS


async def _until(cond, seconds=2.0):
    for _ in range(int(seconds / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met")


async def test_snapshot_waits_for_a_subscribe_in_flight():
    live, client, _, _, clock, universe = make(["RELIANCE"])
    await live.start()
    client.sub_gate = threading.Event()
    universe.append("X")
    upkeep = asyncio.create_task(live.maintain(market_open=True))
    await asyncio.to_thread(client.sub_started.wait, 2)
    client.payload = lambda: payload({"7": {"tsInMillis": ms(clock.now()), "ltp": 5.0}})
    read = asyncio.create_task(live.snapshot())
    await asyncio.sleep(0.05)
    assert not read.done()  # serialised behind the subscribe
    client.sub_gate.set()
    await upkeep
    assert await read == {"X": (5.0, clock.now())}
    assert client.feeds[0].max_active == 1


async def test_stop_during_resync_does_not_touch_the_new_state():
    live, client, _, _, _, universe = make(["RELIANCE"])
    await live.start()
    client.sub_gate = threading.Event()
    universe.append("X")
    upkeep = asyncio.create_task(live.maintain(market_open=True))
    await asyncio.to_thread(client.sub_started.wait, 2)
    stopping = asyncio.create_task(live.stop())
    await asyncio.sleep(0.02)
    client.sub_gate.set()
    await asyncio.gather(upkeep, stopping)
    rec = client.feeds[0]
    assert live.connected is False and live.status()["connected"] is False
    assert rec.closed == 1
    assert sorted(t["exchange_token"] for t in rec.unsub_calls[-1]) == ["2885", "7"]  # the new topic too
    assert rec.subscribed == []
    assert len(client.feeds) == 1  # maintain did not start another one after the stop
    # A stop that lands during the token lookup: the topic is never subscribed on the dropped feed.
    live, client, _, _, _, universe = make(["RELIANCE"])
    await live.start()
    gate = threading.Event()
    orig = client.exchange_token

    def slow(symbol):
        gate.wait(2)
        return orig(symbol)
    client.exchange_token = slow
    universe.append("NEW1")
    upkeep = asyncio.create_task(live.maintain(market_open=True))
    await asyncio.sleep(0.02)
    await live.stop()
    gate.set()
    await upkeep
    rec = client.feeds[0]
    assert len(rec.sub_calls) == 1 and rec.closed == 1 and live.connected is False


async def test_make_feed_finishing_after_its_timeout_is_closed(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, _, _ = make(["RELIANCE"], call_timeout=0.05)
    client.make_gate = threading.Event()
    await live.maintain(market_open=True)
    assert "TimeoutError" in caplog.text and live.connected is False
    client.make_gate.set()
    await _until(lambda: client.feeds and client.feeds[0].closed == 1)
    assert client.feeds[0].sub_calls == []


async def test_subscribe_timeout_unsubscribes_and_closes_the_new_feed(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, _, _ = make(["RELIANCE"], call_timeout=0.05)
    client.sub_gate = threading.Event()
    try:
        await live.maintain(market_open=True)
        assert "TimeoutError" in caplog.text and live.connected is False
        rec = client.feeds[0]
        assert rec.closed == 1 and rec.unsub_calls == [[inst("2885")]]
    finally:
        client.sub_gate.set()


async def test_close_failure_still_drops_the_feed(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, _, _ = make(["RELIANCE"])
    await live.start()
    client.close_fail = ProviderUnavailable("Bearer eyJa.b.c")
    await live.stop()
    assert live.connected is False and client.feeds[0].closed == 1
    assert "close failed (ProviderUnavailable)" in caplog.text and "eyJ" not in caplog.text


async def test_no_tokens_skips_make_feed_and_keeps_the_schedule(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, limiter, clock, _ = make(["RELIANCE", "TCS"])
    client.lookup_fail = {"RELIANCE": ProviderUnavailable("KeyError"), "TCS": ProviderUnavailable("KeyError")}
    await live.maintain(market_open=True)
    # Nothing cached yet: the first failure stops the batch (F1), so TCS is not tried.
    assert client.built_at == [] and limiter.acquired == 1
    assert caplog.text.count("no exchange tokens") == 1
    assert caplog.text.count("token lookups failed") == 1
    clock.advance(59)
    await live.maintain(market_open=True)
    assert client.lookups == ["RELIANCE"]
    client.lookup_fail = {}
    clock.advance(1)
    await live.maintain(market_open=True)
    assert live.connected is True and len(client.built_at) == 1


async def test_maintain_starts_with_the_first_1000_and_warns_once(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, _, clock, _ = make([f"S{i}" for i in range(MAX_SUBSCRIPTIONS + 5)])
    await live.maintain(market_open=True)
    assert live.connected is True
    assert [i["exchange_token"] for i in client.feeds[0].sub_calls[0]] == \
        [str(1000 + n) for n in range(1, MAX_SUBSCRIPTIONS + 1)]
    for _ in range(3):
        clock.advance(1)
        await live.maintain(market_open=True)
    assert caplog.text.count("above 1000") == 1
    assert len(client.feeds[0].sub_calls) == 1 and len(client.feeds) == 1


async def test_market_close_drops_and_closes_the_feed():
    live, client, _, _, clock, _ = make(["RELIANCE"])
    await live.maintain(market_open=True)
    assert live.connected is True
    await live.maintain(market_open=False)
    assert live.connected is False
    client.check_closed(current_open=False)
    assert client.feeds[0].unsub_calls == [[inst("2885")]]
    clock.advance(17 * 3600)
    await live.maintain(market_open=True)  # the next session's first tick starts at once
    assert live.connected is True and len(client.feeds) == 2
    client.check_closed(current_open=True)


def test_constants():
    assert FRESH == dt.timedelta(seconds=10)
    assert BACKOFF == (1, 2, 4, 8, 15)
    assert MAX_SUBSCRIPTIONS == 1000
    assert IST is not None


# ---- Final review F1: a hung or failing instrument download costs one lookup, not one per symbol -------------


async def test_hung_lookups_cost_one_timeout_not_one_per_symbol(caplog):
    caplog.set_level(logging.WARNING)
    symbols = [f"S{i}" for i in range(10)]
    live, client, _, limiter, clock, _ = make(symbols, call_timeout=0.05)
    gate = threading.Event()
    orig = client.exchange_token
    entered = []

    def hung(symbol):  # the SDK's instrument CSV download with no timeout, on a half-open socket
        entered.append(symbol)
        gate.wait(5)
        return orig(symbol)
    client.exchange_token = hung
    try:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await live.maintain(market_open=True)
        assert loop.time() - t0 < 0.5  # one timeout, not ten
        assert entered == ["S0"] and limiter.acquired == 1  # one lookup thread at most
        assert client.built_at == [] and live.connected is False
        assert "TimeoutError" in caplog.text
        assert set(live._lookup_failed) == set(symbols)  # every symbol waits LOOKUP_RETRY
        # While that thread is still stuck, a later rebuild starts no second lookup thread.
        clock.advance(60)
        await live.maintain(market_open=True)
        assert entered == ["S0"]
    finally:
        gate.set()
    # Once the stuck download returns, lookups go ahead again.
    await _until(lambda: client.lookups == ["S0"])
    clock.advance(180)
    await live.maintain(market_open=True)
    assert live.connected is True and entered[1:] == symbols


async def test_cold_cache_failure_stops_the_batch_but_a_warm_cache_skips_one_symbol(caplog):
    caplog.set_level(logging.WARNING)
    live, client, _, limiter, _, _ = make(["RELIANCE", "TCS", "INFY"])
    client.lookup_fail["RELIANCE"] = ProviderUnavailable("ConnectionError")
    await live.start()  # nothing cached yet: the instrument list did not load, so the rest are not tried
    assert client.lookups == ["RELIANCE"] and client.feeds == []
    assert set(live._lookup_failed) == {"RELIANCE", "TCS", "INFY"}
    # With a warm cache, an unknown symbol skips only itself.
    live, client, _, _, _, _ = make(["RELIANCE", "TCS", "INFY"])
    client.lookup_fail["TCS"] = ProviderUnavailable("KeyError")
    await live.start()
    assert client.lookups == ["RELIANCE", "TCS", "INFY"]
    assert client.feeds[0].sub_calls == [[inst("2885"), inst("1594")]]


# ---- Final review F2: an upkeep cancelled by the kill switch or shutdown still closes its feed, promptly -------


async def test_cancelled_start_closes_its_new_feed_without_waiting(monkeypatch):
    live, client, _, _, _, _ = make(["RELIANCE"])
    client.sub_gate = threading.Event()
    unsub_gate = threading.Event()
    orig_unsub = FakeFeed.unsubscribe_ltp

    def hanging_unsub(self, instruments):
        unsub_gate.wait(5)
        return orig_unsub(self, instruments)
    monkeypatch.setattr(FakeFeed, "unsubscribe_ltp", hanging_unsub)
    try:
        task = asyncio.create_task(live.maintain(market_open=True))
        await asyncio.to_thread(client.sub_started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 0.5)  # not held up by the (hanging) unsubscribe
        assert live.connected is False
        await _until(lambda: client.feeds[0].closed == 1)
    finally:
        client.sub_gate.set()
        unsub_gate.set()
    await live.stop()
    client.check_closed(current_open=False)
    # The lock was released: the next upkeep starts a new feed.
    await live.maintain(market_open=True)
    assert live.connected is True and len(client.feeds) == 2


# ---- Post-final fix: a cancel during an old feed's disposal or a hung lookup leaks nothing ---------------------


@pytest.mark.parametrize("hang_in", ["unsubscribe_ltp", "close"])
async def test_cancel_while_disposing_the_old_feed_still_closes_it(monkeypatch, hang_in):
    live, client, _, _, _, _ = make(["RELIANCE"])
    await live.start()
    old = client.feeds[0]
    live._conn.broken = True  # the next due maintain rebuilds: it disposes of the old feed first
    live._anchor = None
    gate, entered = threading.Event(), threading.Event()
    orig = getattr(FakeFeed, hang_in)

    def hang(self, *args):
        entered.set()
        gate.wait(3)
        return orig(self, *args)
    monkeypatch.setattr(FakeFeed, hang_in, hang)
    task = asyncio.create_task(live.maintain(market_open=True))
    try:
        await asyncio.to_thread(entered.wait, 2)
        task.cancel()  # the kill switch or shutdown, mid-disposal
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 0.5)
    finally:
        gate.set()
    await live.stop()  # finds no feed: the old one is closed all the same
    await _until(lambda: old.closed >= 1)
    await asyncio.sleep(0.05)
    assert old.closed == 1 and len(client.feeds) == 1


async def test_cancel_during_a_hung_lookup_still_blocks_a_second_lookup_thread():
    live, client, _, _, clock, _ = make(["S0", "S1"])
    gate, entered = threading.Event(), []
    orig = client.exchange_token

    def hung(symbol):
        entered.append(symbol)
        gate.wait(5)
        return orig(symbol)
    client.exchange_token = hung
    try:
        task = asyncio.create_task(live.maintain(market_open=True))
        await _until(lambda: entered)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        clock.advance(60)
        await live.maintain(market_open=True)  # the download thread is still stuck: no second one
        assert entered == ["S0"] and live.connected is False
    finally:
        gate.set()
    await _until(lambda: client.lookups == ["S0"])
    clock.advance(180)
    await live.maintain(market_open=True)
    assert live.connected is True
