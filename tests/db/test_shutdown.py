"""Shutdown never cancels the feed loop mid-change, and a cancelled save never leaves the engine ahead
of the database (exchange host rule 3: the snapshot and the rows never diverge)."""
import asyncio

import pytest

from backend import main as main_mod
from backend.db import store
from backend.exchange import state_to_dict
from backend.feed import FeedLoop
from tests.db.helpers import limit_buy


class FakeAwake:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


async def _hold_next_save(svc, learner, provider, clock):
    """A resting HAL buy that the next HAL tick fills, with the next database transaction held."""
    await svc.place(learner, limit_buy("c1", "HAL", 1, 3900.0))
    before = state_to_dict(svc.exchange.state)
    svc._db.gate = asyncio.Event()
    provider._ltp["HAL"] = 3890.0
    clock.advance(1)
    return before


async def _release(svc):
    svc._db.armed = True  # the held transaction now fails, so the service reloads its last save
    svc._db.gate.set()
    svc._db.gate = None


async def test_cancelled_save_reloads_the_engine(svc, learner, provider, clock, conn):
    before = await _hold_next_save(svc, learner, provider, clock)
    tick = asyncio.create_task(svc.on_tick("HAL", 3890.0, clock.now()))
    await asyncio.wait_for(svc._db.waiting.wait(), 2)
    assert state_to_dict(svc.exchange.state) != before  # the fill is in memory, not saved
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    svc._db.gate = None
    assert state_to_dict(svc.exchange.state) == before == svc._last_saved
    assert (await store.load_snapshot(conn))[0] == before
    assert svc.exchange.state.orders  # the order is still there, still open
    assert all(o.status.name != "FILLED" for o in svc.exchange.state.orders.values())


async def test_shutdown_never_cancels_a_feed_step_held_in_its_save(svc, learner, provider, clock, conn):
    before = await _hold_next_save(svc, learner, provider, clock)
    saved = await store.load_snapshot(conn)
    feed = FeedLoop(svc, provider, clock, 0.01)
    stop = asyncio.Event()
    feed_task = asyncio.create_task(feed.run_forever(stop))
    await asyncio.wait_for(svc._db.waiting.wait(), 2)
    awake = FakeAwake()
    saved_ok = await asyncio.wait_for(
        main_mod.shutdown(stop, feed_task, [], svc, feed, awake, wait=0.05, feed_wait=0.1), 2)
    assert saved_ok is False  # the feed step did not finish: no shutdown save
    assert not feed_task.done() and not feed_task.cancelled()
    assert await store.load_snapshot(conn) == saved
    assert awake.closed == 1
    await _release(svc)
    await asyncio.wait_for(feed_task, 2)
    assert not feed_task.cancelled()
    assert state_to_dict(svc.exchange.state) == before == (await store.load_snapshot(conn))[0]


async def test_shutdown_saves_when_the_feed_step_finishes(svc, provider, clock, conn):
    feed = FeedLoop(svc, provider, clock, 0.01)
    stop = asyncio.Event()
    feed_task = asyncio.create_task(feed.run_forever(stop))
    await asyncio.sleep(0.02)
    svc._dirty = True
    blocked = asyncio.create_task(asyncio.Event().wait())  # a jobs step that never returns
    awake = FakeAwake()
    saved_ok = await asyncio.wait_for(
        main_mod.shutdown(stop, feed_task, [blocked], svc, feed, awake, wait=0.05, feed_wait=1.0), 2)
    assert saved_ok is True and blocked.cancelled() and feed_task.done() and not feed_task.cancelled()
    assert svc._dirty is False and awake.closed == 1
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)
