"""FeedLoop: prices in market hours, timers always, the daily prune, periodic saves, and
throttled catch-up retries while the service is catching up."""
import asyncio
import dataclasses
import datetime as dt
import logging

from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.feed import FeedLoop
from backend.service import ExchangeService
from engine.core import Bar
from tests.db.helpers import (
    ScriptedProvider, failing_db, limit_buy, one, set_candles, set_fail, set_ltp,
)
from tests.helpers import ist

DAY = dt.date(2026, 12, 8)


def secs(s: str, seconds: int) -> dt.datetime:
    return ist(s) + dt.timedelta(seconds=seconds)


def spy(monkeypatch, obj, name: str) -> list[tuple]:
    """Record every call of obj.name (which still runs)."""
    calls: list[tuple] = []
    real = getattr(obj, name)

    async def wrapper(*args):
        calls.append(args)
        return await real(*args)

    monkeypatch.setattr(obj, name, wrapper)
    return calls


async def test_run_once_ticks_universe_in_market_hours(svc, clock, provider):
    assert len(svc.settings.universe) == 100
    set_ltp(provider, {s: 100.0 for s in svc.settings.universe if s not in ("TCS", "INFY", "HAL")})
    set_ltp(provider, TCS=3901.0)
    clock.advance(1)
    await FeedLoop(svc, provider, clock, 1.0).run_once()
    assert [len(batch) for batch in provider._ltp_calls] == [50, 50]
    polled = sorted(s for batch in provider._ltp_calls for s in batch)
    assert polled == sorted(svc.settings.universe)
    assert svc.exchange.state.last_ticks["TCS"].ltp == 3901.0
    assert svc.exchange.state.last_ticks["TCS"].at == clock.now()
    status = svc.feed_status()
    assert status["requests_last_minute"] == 2 and status["ticks_last_minute"] >= 100


async def test_run_once_outside_hours_no_ticks_but_on_time(svc, conn, clock, provider, learner,
                                                         monkeypatch):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    on_time = spy(monkeypatch, svc, "on_time")
    clock.set(ist("2026-12-08 16:00"))
    await FeedLoop(svc, provider, clock, 1.0).run_once()
    assert provider._ltp_calls == []
    assert on_time == [()]
    # on_time closed the day: the open MIS order was cancelled at the end of the session
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "CANCELLED"


async def test_prune_once_after_close(svc, clock, provider, monkeypatch):
    prune = spy(monkeypatch, svc, "prune")
    feed = FeedLoop(svc, provider, clock, 1.0)
    clock.set(ist("2026-12-08 15:29"))
    await feed.run_once()
    assert prune == []
    clock.set(ist("2026-12-08 15:30"))
    await feed.run_once()
    clock.set(ist("2026-12-08 18:00"))
    await feed.run_once()
    assert prune == [(DAY,)]
    clock.set(ist("2026-12-09 15:31"))
    await feed.run_once()
    assert prune == [(DAY,), (dt.date(2026, 12, 9),)]
    clock.set(ist("2026-12-12 16:00"))  # a Saturday: no session, no prune
    await feed.run_once()
    assert len(prune) == 2


async def test_save_if_dirty_every_30s(svc, conn, clock, provider, monkeypatch):
    save = spy(monkeypatch, svc, "save_if_dirty")
    feed = FeedLoop(svc, provider, clock, 1.0)
    await feed.run_once()
    clock.advance(29)
    await feed.run_once()
    assert len(save) == 1
    clock.advance(1)
    await feed.run_once()
    assert len(save) == 2
    _, saved_at = await store.load_snapshot(conn)
    assert saved_at == clock.now()


class FlakyProvider(ScriptedProvider):
    """get_ltp fails on its first call; the test's stop event is set after the third."""

    def __init__(self, base: ScriptedProvider, stop: asyncio.Event):
        super().__init__(base._ltp)
        self.stop = stop
        self.calls = 0

    async def get_ltp(self, symbols):
        self.calls += 1
        if self.calls == 3:
            self.stop.set()
        if self.calls == 1:
            raise ConnectionError("secret-host:5432 refused")
        return await super().get_ltp(symbols)


async def test_failure_does_not_stop_loop(svc, clock, provider, caplog):
    stop = asyncio.Event()
    flaky = FlakyProvider(provider, stop)
    set_ltp(flaky, TCS=3950.0)
    with caplog.at_level(logging.WARNING, logger="backend.feed"):
        await asyncio.wait_for(FeedLoop(svc, flaky, clock, 0.001).run_forever(stop), 5)
    assert flaky.calls >= 3
    assert svc.exchange.state.last_ticks["TCS"].ltp == 3950.0
    [record] = [r for r in caplog.records if r.name == "backend.feed"]
    assert record.getMessage() == "feed loop step failed: ConnectionError"
    assert record.exc_info is None and "secret-host" not in caplog.text


async def test_run_once_skips_ticks_when_feed_disabled(svc, clock, provider, admin, monkeypatch):
    await svc.reconfigure(dataclasses.replace(svc.settings, feed_enabled=False), admin,
                          "feed_enabled")
    on_time = spy(monkeypatch, svc, "on_time")
    clock.advance(1)
    await FeedLoop(svc, provider, clock, 1.0).run_once()
    assert provider._ltp_calls == []
    assert on_time == [()]


async def restart(conn, clock, provider, hub) -> ExchangeService:
    svc = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub)
    await svc.start()
    return svc


async def test_catching_up_retries_and_resumes(svc, conn, clock, provider, hub, learner,
                                               monkeypatch):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    retries = spy(monkeypatch, again, "retry_catch_up")
    on_time = spy(monkeypatch, again, "on_time")
    feed = FeedLoop(again, provider, clock, 1.0)

    clock.set(secs("2026-12-08 10:31", 4))  # too early: the service declines, not an attempt
    await feed.run_once()
    set_fail(provider, True)
    clock.set(secs("2026-12-08 10:31", 5))
    await feed.run_once()  # an attempt, which fails
    assert len(retries) == 2 and again.catching_up
    set_fail(provider, False)
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 10:40"), 3860, 3860, 3840, 3850, 0)])
    clock.set(secs("2026-12-08 10:32", 4))  # within 60 s of the last attempt
    await feed.run_once()
    assert len(retries) == 2 and again.catching_up
    assert provider._ltp_calls == [] and on_time == []  # nothing else while catching up

    clock.set(secs("2026-12-08 10:41", 5))
    await feed.run_once()
    assert len(retries) == 3 and not again.catching_up
    assert await one(conn, "select filled_at from fills where order_id=%s",
                     order["id"]) == ist("2026-12-08 10:40")
    clock.advance(1)
    await feed.run_once()  # live again: prices and timers
    assert len(provider._ltp_calls) == 2 and on_time == [()]
    assert len(retries) == 3


async def test_catching_up_waits_while_feed_disabled(svc, conn, clock, provider, hub, admin,
                                                     learner, monkeypatch):
    await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    await again.reconfigure(dataclasses.replace(again.settings, feed_enabled=False), admin,
                            "feed_enabled")
    retries = spy(monkeypatch, again, "retry_catch_up")
    feed = FeedLoop(again, provider, clock, 1.0)
    clock.set(secs("2026-12-08 10:35", 5))
    await feed.run_once()
    assert retries == [] and again.catching_up
    await again.reconfigure(dataclasses.replace(again.settings, feed_enabled=True), admin,
                            "feed_enabled")
    await feed.run_once()
    assert len(retries) == 1 and not again.catching_up
