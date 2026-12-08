"""Price sources: PollAll (the fake feed) and GrowwPrices (live feed + batch-LTP fallback), and the reduced
public /health."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from backend.clock import ManualClock
from backend.market.provider import ProviderUnavailable
from backend.market.sources import COLD_EVERY, HOT_EVERY, GrowwPrices, PollAll
from tests.backend.api_stubs import StubService, make_app
from tests.backend.groww_fakes import FakeSDK
from tests.backend.groww_fakes import provider as groww_provider
from tests.helpers import ist

T0 = ist("2026-12-08 10:00")


class FakeLive:
    """Stands in for LiveFeed: `prices` is what the next snapshot delivers (stamped with `clock`)."""

    def __init__(self, clock: ManualClock, prices: dict[str, float] | None = None):
        self.clock = clock
        self.prices = dict(prices or {})
        self.snapshots = 0
        self.maintained: list[bool] = []
        self.stops = 0

    async def snapshot(self):
        self.snapshots += 1
        return {s: (p, self.clock.now()) for s, p in self.prices.items()}

    async def maintain(self, market_open: bool) -> None:
        self.maintained.append(market_open)

    async def stop(self) -> None:
        self.stops += 1

    def status(self) -> dict:
        return {"connected": True, "last_data_at": None}


class RecordingProvider:
    def __init__(self, prices: dict[str, float] | None = None, fail: Exception | None = None,
                 fail_on: set[str] = frozenset()):
        self.prices = prices or {}
        self.fail = fail
        self.fail_on = set(fail_on)  # a call containing any of these raises `fail`
        self.calls: list[list[str]] = []

    async def get_ltp(self, symbols: list[str]) -> dict[str, float]:
        self.calls.append(list(symbols))
        if self.fail is not None and (not self.fail_on or self.fail_on & set(symbols)):
            raise self.fail
        return {s: self.prices.get(s, 100.0) for s in symbols}


def recorder():
    applied: list[tuple[str, float]] = []

    async def apply(symbol: str, ltp: float) -> None:
        applied.append((symbol, ltp))

    return applied, apply


def test_constants():
    assert (HOT_EVERY, COLD_EVERY) == (dt.timedelta(seconds=3), dt.timedelta(seconds=30))


async def test_silent_symbols_fall_back_hot_3s_cold_30s():
    clock = ManualClock(T0)
    live = FakeLive(clock, {"A": 10.0})
    prov = RecordingProvider()
    src = GrowwPrices(live, prov)
    applied, apply = recorder()
    polled_at: dict[str, list[int]] = {s: [] for s in "ABCD"}
    for t in range(31):
        before = len(prov.calls)
        await src.prices(clock.now(), ["A", "B", "C", "D"], {"B"}, apply)
        assert len(prov.calls) - before <= 1  # one get_ltp call per step
        for call in prov.calls[before:]:
            for s in call:
                polled_at[s].append(t)
        clock.advance(1)
    assert polled_at["B"] == list(range(0, 31, 3))
    assert polled_at["C"] == polled_at["D"] == [0, 30]
    assert polled_at["A"] == []
    assert applied.count(("A", 10.0)) == 31
    assert applied[0] == ("A", 10.0)  # live first, then the poll


async def test_live_symbol_that_goes_silent_is_polled():
    clock = ManualClock(T0)
    live = FakeLive(clock, {"A": 10.0})
    prov = RecordingProvider()
    src = GrowwPrices(live, prov)
    _, apply = recorder()
    await src.prices(clock.now(), ["A"], set(), apply)
    assert prov.calls == []
    live.prices = {}
    clock.advance(1)
    await src.prices(clock.now(), ["A"], set(), apply)
    assert prov.calls == [["A"]]


async def test_no_live_polls_everything():
    clock = ManualClock(T0)
    prov = RecordingProvider()
    applied, apply = recorder()
    await GrowwPrices(None, prov).prices(clock.now(), ["A", "B"], set(), apply)
    assert prov.calls == [["A", "B"]] and sorted(applied) == [("A", 100.0), ("B", 100.0)]


async def test_poll_respects_limiter():
    sdk = FakeSDK()
    prov, _, limiter = groww_provider(sdk)
    clock = ManualClock(T0)
    universe = [f"S{i:03d}" for i in range(120)]
    src = GrowwPrices(None, prov)
    _, apply = recorder()
    per_minute: list[int] = []
    for minute in range(3):
        before = len(sdk.calls)
        for _ in range(60):
            await src.prices(clock.now(), universe, set(), apply)
            assert limiter.used_last_minute() <= 250
            clock.advance(1)
        per_minute.append(len(sdk.calls) - before)
    assert per_minute == [6, 6, 6]  # 3 batches of <= 50, every 30 s
    assert all(len(kw["exchange_trading_symbols"]) <= 50 for _, kw in sdk.calls)


async def test_poll_failure_keeps_live_prices():
    clock = ManualClock(T0)
    live = FakeLive(clock, {"A": 10.0})
    prov = RecordingProvider(fail=ProviderUnavailable("Timeout"))
    src = GrowwPrices(live, prov)
    applied, apply = recorder()
    with pytest.raises(ProviderUnavailable):
        await src.prices(clock.now(), ["A", "B"], set(), apply)
    assert applied == [("A", 10.0)]
    # a failed poll is retried at its normal interval (cold: 30 s), not on the next step
    prov.fail = None
    clock.advance(1)
    await src.prices(clock.now(), ["A", "B"], set(), apply)
    assert prov.calls == [["B"]]
    clock.advance(29)
    await src.prices(clock.now(), ["A", "B"], set(), apply)
    assert prov.calls == [["B"], ["B"]] and ("B", 100.0) in applied


async def test_failed_batch_does_not_lose_the_others():
    clock = ManualClock(T0)
    universe = [f"S{i:03d}" for i in range(150)]
    prov = RecordingProvider(fail=ProviderUnavailable("GrowwAPIException"), fail_on={"S075"})
    src = GrowwPrices(None, prov)
    applied, apply = recorder()
    with pytest.raises(ProviderUnavailable):
        await src.prices(clock.now(), universe, set(), apply)
    assert prov.calls == [universe[0:50], universe[50:100], universe[100:150]]
    assert sorted(s for s, _ in applied) == universe[0:50] + universe[100:150]
    clock.advance(1)
    await src.prices(clock.now(), universe, set(), apply)  # all three batches were marked
    assert len(prov.calls) == 3


async def test_failed_symbols_back_off_to_their_interval():
    clock = ManualClock(T0)
    prov = RecordingProvider(fail=ProviderUnavailable("GrowwAPIException"))
    src = GrowwPrices(None, prov)
    _, apply = recorder()
    polled_at: dict[str, list[int]] = {"H": [], "C": []}
    for t in range(31):
        before = len(prov.calls)
        try:
            await src.prices(clock.now(), ["H", "C"], {"H"}, apply)
        except ProviderUnavailable:
            pass
        for call in prov.calls[before:]:
            for s in call:
                polled_at[s].append(t)
        clock.advance(1)
    assert polled_at["H"] == list(range(0, 31, 3))  # hot: every 3 s even while failing
    assert polled_at["C"] == [0, 30]  # cold: every 30 s


async def test_maintain_and_switch_off():
    clock = ManualClock(T0)
    live = FakeLive(clock)
    src = GrowwPrices(live, RecordingProvider())
    await src.maintain(clock.now(), True, True)
    await src.maintain(clock.now(), False, True)
    assert live.maintained == [True, False] and live.stops == 0
    await src.maintain(clock.now(), True, False)
    await src.maintain(clock.now(), True, False)
    assert live.stops == 1 and live.maintained == [True, False]
    await src.maintain(clock.now(), True, True)
    assert live.maintained == [True, False, True]
    await src.maintain(clock.now(), True, False)
    assert live.stops == 2
    await src.close()
    assert live.stops == 3


async def test_groww_prices_without_live_maintain_is_harmless():
    src = GrowwPrices(None, RecordingProvider())
    await src.maintain(T0, True, True)
    await src.maintain(T0, True, False)
    await src.close()


async def test_pollall_matches_old_tick_behaviour():
    prov = RecordingProvider()
    notes: list[int] = []
    src = PollAll(prov, lambda: notes.append(1))
    universe = [f"S{i:03d}" for i in range(100)]
    applied, apply = recorder()
    await src.prices(T0, universe, {"S001"}, apply)
    await src.prices(T0, universe, set(), apply)  # every call polls everything
    assert [len(c) for c in prov.calls] == [50, 50, 50, 50]
    assert len(notes) == 4 and len(applied) == 200
    await src.maintain(T0, True, False)
    await src.close()


def test_health_is_reduced_and_public(verifier):
    service = StubService()
    with TestClient(make_app(verifier, service=service), raise_server_exceptions=False) as c:
        body = c.get("/health").json()
        assert set(body) == {"status", "db", "catching_up", "delayed", "provider",
                             "calendar_warning"}
        assert (body["status"], body["delayed"], body["provider"]) == ("ok", False, "fake")
        assert "login" not in str(body) and "requests_last_minute" not in str(body)
        service.delayed_flag = True
        body = c.get("/health").json()
        assert (body["status"], body["delayed"]) == ("degraded", True)


# ---- Final review F2: a live-feed (re)build never holds up batch-LTP polling ----------------------------------

import asyncio  # noqa: E402


class BlockingLive(FakeLive):
    """A LiveFeed whose maintain (a start or rebuild) hangs until `gate` is set; counts runs in flight."""

    def __init__(self, clock):
        super().__init__(clock)
        self.gate = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0
        self.cancelled = 0
        self.finished = 0

    async def maintain(self, market_open: bool) -> None:
        self.maintained.append(market_open)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await self.gate.wait()
            self.finished += 1
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.in_flight -= 1


async def test_hot_symbols_polled_while_a_rebuild_hangs():
    clock = ManualClock(T0)
    live = BlockingLive(clock)
    prov = RecordingProvider()
    src = GrowwPrices(live, prov)
    applied, apply = recorder()
    for _ in range(10):  # ten 1-second steps, each maintain then prices, as FeedLoop runs them
        await asyncio.wait_for(src.maintain(clock.now(), True, True), 1)
        await asyncio.wait_for(src.prices(clock.now(), ["HOT", "COLD"], {"HOT"}, apply), 1)
        clock.advance(1)
    assert [c for c in prov.calls if "HOT" in c] == [["HOT", "COLD"], ["HOT"], ["HOT"], ["HOT"]]
    assert applied.count(("HOT", 100.0)) == 4
    assert live.maintained == [True] and live.max_in_flight == 1  # single flight: no second build
    live.gate.set()
    await asyncio.sleep(0)
    await src.maintain(clock.now(), True, True)  # the finished build makes room for the next upkeep
    await asyncio.sleep(0)
    assert live.maintained == [True, True] and live.finished == 2
    await src.close()


async def test_kill_switch_and_close_cancel_a_hanging_rebuild():
    clock = ManualClock(T0)
    live = BlockingLive(clock)
    src = GrowwPrices(live, RecordingProvider())
    await src.maintain(clock.now(), True, True)
    assert live.in_flight == 1
    await asyncio.wait_for(src.maintain(clock.now(), True, False), 1)  # the kill switch
    assert live.cancelled == 1 and live.in_flight == 0 and live.stops == 1
    await src.maintain(clock.now(), True, False)
    assert live.maintained == [True] and live.stops == 1  # nothing runs while switched off
    await src.maintain(clock.now(), True, True)
    assert live.in_flight == 1
    await asyncio.wait_for(src.close(), 1)  # shutdown: cancelled and awaited, never orphaned
    assert live.cancelled == 2 and live.in_flight == 0 and live.stops == 2
    assert src._upkeep is None


async def test_a_failed_upkeep_is_logged_by_type_only(caplog):
    clock = ManualClock(T0)
    live = FakeLive(clock)

    async def boom(market_open: bool) -> None:
        raise ProviderUnavailable("Bearer s3cr3t")
    live.maintain = boom
    src = GrowwPrices(live, RecordingProvider())
    await src.maintain(clock.now(), True, True)
    await asyncio.sleep(0)
    await src.maintain(clock.now(), True, True)
    assert "ProviderUnavailable" in caplog.text and "s3cr3t" not in caplog.text
    await src.close()
