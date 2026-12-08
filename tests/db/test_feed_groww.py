"""FeedLoop with GrowwPrices, the "Prices delayed" signal and the Groww feed-health fields."""
import asyncio
import dataclasses
import datetime as dt
import logging

import pytest
import pytest_asyncio

from backend.db.database import ConnectionDatabase
from backend.exchange import Status
from backend.feed import FeedLoop
from backend.market.provider import ProviderUnavailable
from backend.market.sources import GrowwPrices
from backend.service import ExchangeService
from tests.db.conftest import START_PRICES
from tests.db.helpers import failing_db, limit_buy, set_fail
from tests.helpers import ist


def secs(hhmm: str, seconds: int) -> dt.datetime:
    return ist(f"2026-12-08 {hhmm}") + dt.timedelta(seconds=seconds)


class FakeLive:
    """Stands in for LiveFeed. `prices` is what each snapshot delivers, stamped `stamp` (default: an hour old,
    so a test can see the feed's own time is never used)."""

    def __init__(self, prices: dict[str, float] | None = None, stamp: dt.datetime | None = None):
        self.prices = dict(prices or {})
        self.stamp = stamp or ist("2026-12-08 09:00")
        self.snapshots = 0
        self.maintained: list[bool] = []
        self.stops = 0

    async def snapshot(self):
        self.snapshots += 1
        return {s: (p, self.stamp) for s, p in self.prices.items()}

    async def maintain(self, market_open: bool) -> None:
        self.maintained.append(market_open)

    async def stop(self) -> None:
        self.stops += 1

    def status(self) -> dict:
        return {"connected": True, "last_data_at": "2026-12-08T10:00:00+05:30"}


def market_buy(cid: str, symbol: str, qty: int) -> dict:
    return {"client_order_id": cid, "symbol": symbol, "side": "BUY", "product": "MIS",
            "type": "MARKET", "qty": qty, "limit_price": None, "trigger_price": None}


def feed_events(inbox: list[dict]) -> list[dict]:
    return [m for m in inbox if m["type"] == "feed"]


async def switch_feed(svc, admin, on: bool) -> None:
    await svc.reconfigure(dataclasses.replace(svc.settings, feed_enabled=on), admin, "feed_enabled")


@pytest_asyncio.fixture
async def login():
    return {"logged_in": True, "logged_in_at": None, "last_error": None, "next_try_at": None,
            "attempts_today": 1, "message": None}


@pytest_asyncio.fixture
async def groww_svc(conn, clock, provider, hub, login):
    """Like svc, but built the way FEED=groww builds it."""
    service = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub,
                              provider_name="groww", request_limit=250,
                              login_status=lambda: login, request_counter=lambda: 17,
                              live_status=lambda: FakeLive().status())
    await service.start()
    for symbol, ltp in START_PRICES.items():
        await service.on_tick(symbol, ltp, clock.now())
    return service


async def test_feedloop_applies_live_then_polls_due_symbols(svc, clock, provider):
    live = FakeLive({"TCS": 3911.0})
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    clock.advance(1)
    await feed.run_once()
    assert live.maintained == [True] and live.snapshots == 1
    tick = svc.exchange.state.last_ticks["TCS"]
    assert (tick.ltp, tick.at) == (3911.0, clock.now())  # stamped with clock.now(), not the feed's time
    polled = [s for call in provider._ltp_calls for s in call]
    assert "TCS" not in polled and sorted(polled) == sorted(set(svc.settings.universe) - {"TCS"})
    assert svc.exchange.state.last_ticks["INFY"].at == clock.now()
    provider._ltp_calls.clear()
    clock.advance(1)
    await feed.run_once()  # nothing due yet: every cold symbol was polled 1 s ago
    assert provider._ltp_calls == []


async def test_feedloop_hot_symbols_polled_every_3s(svc, clock, provider, learner):
    await svc.place(learner, limit_buy("c1", "HAL", 1, 3000.0))
    assert svc.hot_symbols() == {"HAL"}
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(None, provider))
    await feed.run_once()
    provider._ltp_calls.clear()
    for _ in range(6):
        clock.advance(1)
        await feed.run_once()
    assert provider._ltp_calls == [["HAL"], ["HAL"]]


async def test_poll_failure_is_raised_after_live_applied(svc, clock, provider):
    live = FakeLive({"TCS": 3912.0})
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    set_fail(provider, True)
    clock.advance(1)
    with pytest.raises(ConnectionError):
        await feed.run_once()
    assert svc.exchange.state.last_ticks["TCS"].ltp == 3912.0


async def test_switch_off_stops_live_feed_and_polls(svc, clock, provider, admin):
    live = FakeLive({"TCS": 3913.0})
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    await feed.run_once()
    calls = len(provider._ltp_calls)
    await switch_feed(svc, admin, False)
    for _ in range(3):
        clock.advance(1)
        await feed.run_once()
    assert live.stops == 1 and live.snapshots == 1 and live.maintained == [True]
    assert len(provider._ltp_calls) == calls
    await switch_feed(svc, admin, True)
    clock.advance(1)
    await feed.run_once()
    assert live.maintained == [True, True] and live.snapshots == 2


async def test_maintain_not_called_while_catching_up(svc, clock, provider, monkeypatch):
    live = FakeLive()
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    monkeypatch.setattr(svc, "_catching_up", True)
    monkeypatch.setattr(svc, "retry_catch_up", _no_retry)
    await feed.run_once()
    assert live.maintained == [] and live.snapshots == 0


async def _no_retry() -> bool:
    return False


async def test_maintain_runs_outside_market_hours(svc, clock, provider):
    live = FakeLive({"TCS": 1.0})
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    clock.set(ist("2026-12-08 16:00"))
    await feed.run_once()
    assert live.maintained == [False] and live.snapshots == 0


async def test_delayed_flag_and_ws_event(svc, clock, hub, admin):
    inbox = hub.inbox("anyone")
    clock.set(secs("10:00", 59))
    assert svc.delayed(clock.now()) is False
    await svc.check_delayed()
    assert feed_events(inbox) == []
    clock.set(secs("10:01", 1))
    assert svc.delayed(clock.now()) is True
    await svc.check_delayed()
    await svc.check_delayed()
    assert feed_events(inbox) == [{"type": "feed", "delayed": True}]
    assert svc.market()["delayed"] is True and svc.feed_status()["delayed"] is True
    clock.set(secs("10:01", 5))
    await svc.on_tick("TCS", 3900.0, clock.now())
    assert svc.delayed(clock.now()) is False
    await svc.check_delayed()
    assert feed_events(inbox) == [{"type": "feed", "delayed": True},
                                  {"type": "feed", "delayed": False}]
    clock.set(ist("2026-12-08 10:03"))
    assert svc.delayed(clock.now()) is True
    await switch_feed(svc, admin, False)
    assert svc.delayed(clock.now()) is False
    assert svc.market()["delayed"] is False


async def test_delayed_false_when_market_closed(svc, clock):
    clock.set(ist("2026-12-08 16:00"))
    assert svc.delayed(clock.now()) is False


async def test_feedloop_publishes_delayed(svc, clock, provider, hub, caplog):
    inbox = hub.inbox("anyone")
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(None, provider))
    set_fail(provider, True)
    clock.set(secs("10:01", 1))
    with caplog.at_level(logging.INFO):
        try:
            await feed.run_once()
        except ConnectionError:
            pass
    assert feed_events(inbox) == [{"type": "feed", "delayed": True}]
    assert any("delayed" in r.getMessage() for r in caplog.records)
    set_fail(provider, False)
    clock.advance(1)
    await feed.run_once()  # the failed (cold) symbols back off: no poll, still delayed
    assert feed_events(inbox) == [{"type": "feed", "delayed": True}]
    clock.advance(29)
    await feed.run_once()  # 30 s after the failed attempt they are polled again
    assert feed_events(inbox)[-1] == {"type": "feed", "delayed": False}


async def test_delayed_when_not_logged_in(groww_svc, clock, hub, login):
    assert groww_svc.delayed(clock.now()) is False
    login["logged_in"] = False
    assert groww_svc.delayed(clock.now()) is True
    inbox = hub.inbox("anyone")
    await groww_svc.check_delayed()
    assert feed_events(inbox) == [{"type": "feed", "delayed": True}]


async def test_feed_status_reports_groww_fields(groww_svc, clock, login):
    status = groww_svc.feed_status()
    assert groww_svc.provider_name == "groww"
    assert status["provider"] == "groww" and status["request_limit_per_minute"] == 250
    assert status["requests_last_minute"] == 17
    assert status["login"] == login
    assert status["live"] == {"connected": True, "last_data_at": "2026-12-08T10:00:00+05:30"}
    assert status["delayed"] is False
    assert {"enabled", "last_tick_at", "ticks_last_minute", "stale_symbols"} <= set(status)


async def test_feed_status_fake_defaults(svc):
    status = svc.feed_status()
    assert svc.provider_name == "fake"
    assert (status["provider"], status["request_limit_per_minute"], status["login"],
            status["live"]) == ("fake", None, None, None)


async def test_stale_symbol_rejects_market_order_pending_limit_waits(svc, clock, hub, learner):
    pending, _ = await svc.place(learner, limit_buy("c1", "TCS", 1, 3800.0))
    assert pending["status"] == "OPEN"
    clock.advance(61)
    row, _ = await svc.place(learner, market_buy("c2", "TCS", 1))
    assert (row["status"], row["reject_reason"]) == ("REJECTED", "Price not live right now")
    assert svc.exchange.state.orders[pending["id"]].status == Status.OPEN


async def test_provider_unavailable_is_a_poll_failure(svc, clock):
    class Down:
        async def get_ltp(self, symbols):
            raise ProviderUnavailable("NotLoggedIn")

    live = FakeLive({"TCS": 3914.0})
    feed = FeedLoop(svc, Down(), clock, 1.0, source=GrowwPrices(live, Down()))
    clock.advance(1)
    with pytest.raises(ProviderUnavailable):
        await feed.run_once()
    assert svc.exchange.state.last_ticks["TCS"].ltp == 3914.0


async def test_switch_off_while_catching_up_stops_live_feed(svc, clock, provider, admin, monkeypatch):
    live = FakeLive({"TCS": 1.0})
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    monkeypatch.setattr(svc, "_catching_up", True)
    monkeypatch.setattr(svc, "retry_catch_up", _no_retry)
    await feed.run_once()
    assert live.maintained == [] and live.stops == 0  # feed on, market open: never started while catching up
    await switch_feed(svc, admin, False)
    await feed.run_once()
    await feed.run_once()
    assert live.stops == 1 and live.maintained == [] and live.snapshots == 0
    assert provider._ltp_calls == []


async def test_market_close_while_catching_up_drops_live_feed(svc, clock, provider, monkeypatch):
    live = FakeLive()
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    monkeypatch.setattr(svc, "_catching_up", True)
    monkeypatch.setattr(svc, "retry_catch_up", _no_retry)
    clock.set(ist("2026-12-08 15:31"))
    await feed.run_once()
    assert live.maintained == [False] and live.snapshots == 0


# ---- Final review F2: a hanging live-feed build does not hold up the step ------------------------------------


class HangingLive(FakeLive):
    """A live feed whose upkeep (the first start, or a rebuild) never finishes until released."""

    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()
        self.cancelled = 0

    async def maintain(self, market_open: bool) -> None:
        self.maintained.append(market_open)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


async def test_feedloop_polls_hot_symbols_while_the_live_build_hangs(svc, clock, provider, learner, hub):
    await svc.place(learner, limit_buy("c1", "HAL", 1, 3000.0))
    inbox = hub.inbox("anyone")
    live = HangingLive()
    feed = FeedLoop(svc, provider, clock, 1.0, source=GrowwPrices(live, provider))
    await asyncio.wait_for(feed.run_once(), 1)
    provider._ltp_calls.clear()
    for _ in range(6):
        clock.advance(1)
        await asyncio.wait_for(feed.run_once(), 1)
    assert provider._ltp_calls == [["HAL"], ["HAL"]]  # every 3 s, as without a live feed
    assert live.maintained == [True]  # one build in flight, not one per step
    assert feed_events(inbox) == []  # never "Prices delayed"
    await asyncio.wait_for(feed.close(), 1)  # shutdown cancels the hanging build
    assert live.cancelled == 1 and live.stops == 1
