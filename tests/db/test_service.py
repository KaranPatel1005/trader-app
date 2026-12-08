"""ExchangeService: one lock, one transaction per call, rollback on a failed save, startup
catch-up, and the read helpers."""
import asyncio
import dataclasses
import datetime as dt
import uuid

import psycopg
import pytest

from backend.clock import ManualClock
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.exchange import Status, state_to_dict
from backend.exchange.catchup import NOTE
from backend.service import ExchangeService, Refused, SaveFailed
from backend.settings_store import WalletLimits
from engine.core import Bar
from tests.db.helpers import (
    ScriptedProvider, arm_db_failure, arm_db_read_failure, failing_db, limit_buy, make_user, one,
    set_candles, set_fail,
)
from tests.helpers import ist

DAY = dt.date(2026, 12, 8)
CATCHING_UP = "Practice exchange is catching up"


def secs(s: str, seconds: int) -> dt.datetime:
    return ist(s) + dt.timedelta(seconds=seconds)


async def refused(coro, status: int, detail: str | None = None) -> Refused:
    with pytest.raises(Refused) as info:
        await coro
    assert info.value.status == status
    if detail is not None:
        assert info.value.detail == detail
    return info.value


async def user_with_disclaimer(conn, clock, email: str) -> str:
    uid = await make_user(conn, email)
    await store.set_disclaimer(conn, uid, clock.now())
    return uid


async def restart(conn, clock, provider, hub) -> ExchangeService:
    svc = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub)
    await svc.start()
    return svc


async def filled_buy(svc, clock, user, cid="c1") -> dict:
    """A filled MIS buy of 10 TCS at the 10:00 session."""
    order, _ = await svc.place(user, limit_buy(cid, "TCS", 10, 3900.0))
    clock.advance(1)
    await svc.on_tick("TCS", 3899.0, clock.now())
    return order


async def pruned_filled_order(svc, conn, clock, learner) -> dict:
    """A filled order of 2026-12-08, closed at 16:00 and pruned on 2026-12-09 10:00."""
    order = await filled_buy(svc, clock, learner)
    clock.set(ist("2026-12-08 16:00"))
    await svc.on_time()
    clock.set(ist("2026-12-09 10:00"))
    assert await svc.prune(dt.date(2026, 12, 9)) >= 1
    assert order["id"] not in svc.exchange.state.orders
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "FILLED"
    return order


# --- placing, saving, rollback -------------------------------------------------------------------

async def test_place_limit_then_tick_fills_and_saves(svc, conn, clock, learner):
    order, created = await svc.place(learner, limit_buy("c1", "TCS", 10, 3900.0))
    assert created and order["status"] == "OPEN"
    clock.advance(1)
    await svc.on_tick("TCS", 3899.0, clock.now())
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "FILLED"
    assert await one(conn, "select count(*) from fills where order_id=%s", order["id"]) == 1
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)


async def test_concurrent_duplicate_place_creates_one(svc, conn, learner):
    r = await asyncio.gather(*(svc.place(learner, limit_buy("dup", "TCS", 1, 3900.0))
                               for _ in range(5)))
    assert sum(created for _, created in r) == 1 and len({o["id"] for o, _ in r}) == 1
    assert await one(conn, "select count(*) from orders where client_order_id='dup'") == 1


async def test_duplicate_after_prune_answered_from_db(svc, conn, clock, learner):
    order = await pruned_filled_order(svc, conn, clock, learner)
    again, created = await svc.place(learner, limit_buy("c1", "TCS", 10, 3900.0))
    assert not created and again["id"] == order["id"] and again["status"] == "FILLED"


async def test_save_failure_rolls_engine_back(svc, conn, learner):
    arm_db_failure(svc)
    before = state_to_dict(svc.exchange.state)
    with pytest.raises(SaveFailed) as info:
        await svc.place(learner, limit_buy("c2", "TCS", 1, 3900.0))
    assert (info.value.status, info.value.detail) == (503, "Could not save, try again")
    assert state_to_dict(svc.exchange.state) == before
    assert await one(conn, "select count(*) from orders where client_order_id='c2'") == 0
    order, created = await svc.place(learner, limit_buy("c2", "TCS", 1, 3900.0))
    assert created and order["status"] == "OPEN"


async def test_engine_value_error_reloads_and_answers_500(svc, learner, caplog):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 1, 3900.0))
    before = state_to_dict(svc.exchange.state)

    def boom(*args, **kwargs):
        raise ValueError("engine bug")

    svc.exchange.cancel = boom
    await refused(svc.cancel(learner, order["id"]), 500, "Internal error")
    assert "engine bug" in caplog.text
    assert state_to_dict(svc.exchange.state) == before
    assert (await svc.cancel(learner, order["id"]))["status"] == "CANCELLED"


async def test_lock_serialises_slow_save(svc, conn, learner):
    db = svc._db
    db.gate, db.waiting = asyncio.Event(), asyncio.Event()
    a = asyncio.create_task(svc.place(learner, limit_buy("a", "TCS", 1, 3900.0)))
    await db.waiting.wait()  # A is inside its save
    b = asyncio.create_task(svc.place(learner, limit_buy("b", "TCS", 1, 3900.0)))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not a.done() and not b.done()
    cids = {o.client_order_id for o in svc.exchange.state.orders.values()}
    assert "a" in cids and "b" not in cids  # B waits for the lock before touching the engine
    db.gate.set()
    (oa, ca), (ob, cb) = await asyncio.gather(a, b)
    assert ca and cb
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)


async def test_events_published_to_owner_only(svc, conn, clock, hub, learner):
    other = await user_with_disclaimer(conn, clock, "other@x.test")
    await svc.open_wallet(other, 50000)
    mine, theirs = hub.inbox(learner), hub.inbox(other)
    watcher = hub.inbox(other, ["TCS"])
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3900.0))
    assert [e["type"] for e in mine] == ["order", "wallet"]
    assert mine[0]["order"]["id"] == order["id"]
    assert theirs == []
    clock.advance(1)
    await svc.on_tick("TCS", 3899.0, clock.now())
    assert {"type": "price", "symbol": "TCS", "ltp": 3899.0,
            "at": clock.now().isoformat()} == watcher[0]
    assert [e["type"] for e in watcher if e["type"] != "price"] == []
    assert "fill" in [e["type"] for e in mine] and theirs == []


# --- restart and catch-up ------------------------------------------------------------------------

async def test_restart_restores_state(svc, conn, clock, provider, hub, learner):
    await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    again = await restart(conn, clock, provider, hub)
    assert again.catching_up and again.live_from == ist("2026-12-08 10:01")
    assert state_to_dict(again.exchange.state) == state_to_dict(svc.exchange.state)
    open_orders = [o.client_order_id for o in again.exchange.state.orders.values()
                   if o.status == Status.OPEN]
    assert open_orders == ["c1"]
    [wallet] = [w for w in again.exchange.state.wallets.values() if w.user_id == learner]
    assert wallet.cash == 100000 and wallet.blocked_cash > 0


async def test_startup_catch_up_fills_from_candles(svc, conn, clock, provider, hub, learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 10:30"), 3860, 3865, 3845, 3850, 0)])
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    assert again.live_from == ist("2026-12-08 10:31")
    inbox = hub.inbox(learner)
    clock.set(secs("2026-12-08 10:31", 4))
    assert await again.retry_catch_up() is False
    assert again.catching_up
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "OPEN"
    clock.set(secs("2026-12-08 10:31", 5))
    assert await again.retry_catch_up() is True
    assert not again.catching_up
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "FILLED"
    assert await one(conn, "select source from fills where order_id=%s", order["id"]) == "catch_up"
    assert await one(conn, "select count(*) from outages where caught_up_at = %s",
                     clock.now()) == 1
    assert [e.get("note") for e in inbox if e["type"] == "fill"] == [NOTE]
    assert (await store.load_snapshot(conn))[0] == state_to_dict(again.exchange.state)


async def test_ticks_before_live_from_ignored(svc, conn, clock, provider, hub, learner):
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    await refused(again.on_tick("TCS", 4000.0, clock.now()), 503, CATCHING_UP)
    clock.set(secs("2026-12-08 10:31", 5))
    assert await again.retry_catch_up() is True
    await again.on_tick("TCS", 4000.0, secs("2026-12-08 10:30", 50))
    assert again.exchange.state.last_ticks["TCS"].ltp == 3900.0
    await again.on_tick("TCS", 4000.0, clock.now())
    assert again.exchange.state.last_ticks["TCS"].ltp == 4000.0


async def test_catch_up_failure_blocks_everything(svc, conn, clock, provider, hub, learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    fresh = await user_with_disclaimer(conn, clock, "fresh@x.test")
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    set_fail(provider, True)
    clock.set(secs("2026-12-08 10:31", 5))
    assert await again.retry_catch_up() is False
    clock.advance(10)
    assert await again.retry_catch_up() is False
    assert await one(conn, "select count(*) from outages") == 1
    assert await one(conn, "select problems from outages") == "ConnectionError"
    before = await store.load_snapshot(conn)
    await refused(again.place(learner, limit_buy("c2", "TCS", 1, 3900.0)), 503, CATCHING_UP)
    await refused(again.open_wallet(fresh, 50000), 503, CATCHING_UP)
    await refused(again.on_time(), 503, CATCHING_UP)
    await refused(again.save_if_dirty(), 503, CATCHING_UP)
    await refused(again.cancel(learner, order["id"]), 503, CATCHING_UP)
    assert await store.load_snapshot(conn) == before
    set_fail(provider, False)
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 10:05"), 3860, 3860, 3840, 3850, 0)])
    clock.advance(30)
    assert await again.retry_catch_up() is True
    assert await one(conn, "select filled_at from fills where order_id=%s",
                     order["id"]) == ist("2026-12-08 10:05")
    assert await one(conn, "select count(*) from outages") == 2


async def test_start_refuses_clock_before_saved_state(svc, conn, clock, provider, hub, learner):
    clock.set(ist("2026-12-08 09:59"))
    service = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub)
    with pytest.raises(RuntimeError, match="The clock is before the saved exchange state"):
        await service.start()


# --- wallets -------------------------------------------------------------------------------------

async def test_open_wallet_limits(svc, conn, clock):
    uid = await user_with_disclaimer(conn, clock, "new@x.test")
    await refused(svc.open_wallet(uid, 9999), 422,
                  "Amount must be between ₹10,000 and ₹1,00,00,000")
    await refused(svc.open_wallet(uid, 10_000_001), 422)
    wallet = await svc.open_wallet(uid, 10000)
    assert wallet["user_id"] == uid and wallet["cash"] == 10000
    assert (await store.active_wallet(conn, uid))["id"] == wallet["id"]
    await refused(svc.open_wallet(uid, 10000), 409, "You already have a practice wallet")
    no_disclaimer = await make_user(conn, "nod@x.test")
    await refused(svc.open_wallet(no_disclaimer, 10000), 409, "Accept the disclaimer first")


async def test_reset_refused_with_open_order(svc, learner):
    await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    await refused(svc.reset_wallet(learner, 50000), 409, "Close open orders and positions first")


async def test_reset_archives_old_wallet(svc, conn, admin, learner):
    old = await store.active_wallet(conn, learner)
    new = await svc.reset_wallet(learner, 50000, actor=admin)
    assert new["id"] != old["id"] and new["cash"] == 50000
    assert await one(conn, "select active from wallets where id=%s", old["id"]) is False
    assert await one(conn, "select archived_at from wallets where id=%s", old["id"]) is not None
    assert (await store.active_wallet(conn, learner))["id"] == new["id"]
    assert await store.reset_count(conn, learner) == 1
    assert set(svc.exchange.state.wallets) >= {new["id"]}
    assert old["id"] not in svc.exchange.state.wallets
    assert await one(conn, "select count(*) from audit_log where actor=%s and target=%s",
                     admin, learner) == 1


async def test_reset_wallet_limits(svc, conn, learner):
    old = await store.active_wallet(conn, learner)
    await refused(svc.reset_wallet(learner, 9999), 422,
                  "Amount must be between ₹10,000 and ₹1,00,00,000")
    await refused(svc.reset_wallet(learner, 10_000_001), 422)
    assert (await store.active_wallet(conn, learner))["id"] == old["id"]
    assert (await svc.reset_wallet(learner, 10000))["cash"] == 10000
    assert await one(conn, "select count(*) from audit_log") == 0  # no actor: no audit row


async def test_place_without_wallet_and_squareoff_id(svc, conn, clock):
    uid = await user_with_disclaimer(conn, clock, "nowallet@x.test")
    await refused(svc.place(uid, limit_buy("c1", "TCS", 1, 3900.0)), 409,
                  "Choose a practice amount first")
    await refused(svc.place(uid, limit_buy("squareoff-x", "TCS", 1, 3900.0)), 422,
                  "Invalid order id")


# --- session events ------------------------------------------------------------------------------

async def test_save_if_dirty_persists_last_ticks(svc, conn, clock, learner):
    clock.advance(1)
    await svc.on_tick("TCS", 3910.0, clock.now())
    assert (await store.load_snapshot(conn))[0] != state_to_dict(svc.exchange.state)
    await svc.save_if_dirty()
    snap, saved_at = await store.load_snapshot(conn)
    assert snap == state_to_dict(svc.exchange.state) and saved_at == clock.now()


async def test_squareoff_at_1510(svc, conn, clock, learner):
    await filled_buy(svc, clock, learner)
    assert await one(conn, "select qty from positions where user_id=%s", learner) == 10
    clock.set(ist("2026-12-08 15:10"))
    await svc.on_time()
    sell = await one(conn, "select id from orders where user_id=%s and square_off", learner)
    assert await one(conn, "select status from orders where id=%s", sell) == "OPEN"
    clock.advance(1)
    await svc.on_tick("TCS", 3905.0, clock.now())
    assert await one(conn, "select status from orders where id=%s", sell) == "FILLED"
    assert await one(conn, "select count(*) from positions where user_id=%s", learner) == 0


async def test_squareoff_saves_despite_user_squareoff_like_id(svc, conn, clock, learner):
    await filled_buy(svc, clock, learner)
    wallet = await store.active_wallet(conn, learner)
    cid = f"squareoff-2026-12-08-TCS-{wallet['id']}"
    await refused(svc.place(learner, limit_buy(cid, "TCS", 1, 3900.0)), 422, "Invalid order id")
    await conn.execute(
        "insert into orders (id, client_order_id, user_id, wallet_id, symbol, qty, status,"
        " reject_reason, triggered, square_off, seq, placed_at, updated_at) values"
        " (gen_random_uuid(), %s, %s, %s, 'TCS', 1, 'REJECTED', 'Invalid order', false, false,"
        " 999, now(), now())", [cid, learner, wallet["id"]])
    clock.set(ist("2026-12-08 15:10"))
    await svc.on_time()
    assert await one(conn, "select status from orders where client_order_id=%s and square_off",
                     cid) == "OPEN"
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)


async def test_cancel_pruned_order_409(svc, conn, clock, learner):
    order = await pruned_filled_order(svc, conn, clock, learner)
    await refused(svc.cancel(learner, order["id"]), 409, "Order is not open")
    stranger = await user_with_disclaimer(conn, clock, "stranger@x.test")
    await refused(svc.cancel(stranger, order["id"]), 404, "Order not found")
    await refused(svc.modify(learner, "not-a-uuid", qty=1), 404, "Order not found")


async def test_cancel_and_modify_refusals(svc, conn, clock, learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    other = await user_with_disclaimer(conn, clock, "other@x.test")
    await svc.open_wallet(other, 50000)
    await refused(svc.cancel(other, order["id"]), 404, "Order not found")
    modified = await svc.modify(learner, order["id"], qty=5)
    assert modified["qty"] == 5
    assert await one(conn, "select qty from orders where id=%s", order["id"]) == 5
    assert (await svc.cancel(learner, order["id"]))["status"] == "CANCELLED"
    await refused(svc.cancel(learner, order["id"]), 409, "Order is not open")


# --- admin operations ----------------------------------------------------------------------------

async def test_remove_user_disables_profile(svc, conn, hub, admin, learner):
    closed = []
    sub = hub.connect(learner, lambda m: asyncio.sleep(0))

    async def close(code, reason):
        closed.append((code, reason))

    sub.close = close
    assert await svc.remove_user(learner, admin) == 1
    assert await one(conn, "select disabled from profiles where id=%s", learner) is True
    assert await one(conn, "select count(*) from wallets where user_id=%s and active",
                     learner) == 0
    assert await one(conn, "select count(*) from wallets where user_id=%s and archived_at"
                           " is not null", learner) == 1
    assert not any(w.user_id == learner for w in svc.exchange.state.wallets.values())
    assert await one(conn, "select count(*) from audit_log where actor=%s and target=%s",
                     admin, learner) == 1
    assert closed == [(4403, "Account removed")]


async def test_split_ex_date_must_be_next_trading_day(svc, conn, clock, admin):
    clock.advance(1)
    await svc.on_tick("ITC", 20.0, clock.now())
    clock.set(ist("2026-12-11 16:00"))  # a Friday
    monday, tuesday = dt.date(2026, 12, 14), dt.date(2026, 12, 15)
    late = "Apply this on the evening before the ex-date"
    await refused(svc.apply_split(admin, "TCS", "split", 2, 1, tuesday), 409, late)
    await refused(svc.apply_split(admin, "TCS", "split", 2, 1, dt.date(2026, 12, 11)), 409, late)
    await refused(svc.apply_split(admin, "NOPE", "split", 2, 1, monday), 404, "Unknown symbol")
    for num, den in ((1, 1), (1001, 1), (2, 0), (True, 1)):
        await refused(svc.apply_split(admin, "TCS", "split", num, den, monday), 422)
    await refused(svc.apply_split(admin, "ITC", "split", 1000, 1, monday), 422)  # ltp < tick
    out = await svc.apply_split(admin, "TCS", "split", 2, 1, monday)
    assert out["holdings_changed"] == 0 and out["action"]["ratio_num"] == 2
    assert out["action"]["ex_date"] == monday
    assert svc.exchange.state.last_ticks["TCS"].ltp == 1950.0
    assert await one(conn, "select count(*) from corporate_actions") == 1
    assert await one(conn, "select count(*) from audit_log where actor=%s", admin) == 1
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)


async def test_split_engine_refusal_409(svc, clock, admin, learner):
    await svc.place(learner, {**limit_buy("c1", "TCS", 1, 3850.0), "product": "CNC"})
    clock.set(ist("2026-12-08 16:00"))
    await refused(svc.apply_split(admin, "TCS", "bonus", 2, 1, dt.date(2026, 12, 9)), 409,
                  "Close open orders in TCS first")


async def test_reconfigure_refuses_removing_used_symbol(svc, conn, admin, learner):
    await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    new = dataclasses.replace(svc.settings,
                              universe=tuple(s for s in svc.settings.universe if s != "TCS"))
    await refused(svc.reconfigure(new, admin, "universe"), 409, "Still in use: TCS")
    assert "TCS" in svc.settings.universe


async def test_reconfigure_updates_live_settings(svc, conn, clock, admin):
    new = dataclasses.replace(svc.settings,
                              wallet_limits=WalletLimits(20000, 10000000, (50000,)))
    await svc.reconfigure(new, admin, "wallet_limits")
    assert svc.settings.wallet_limits.min == 20000
    assert (await one(conn, "select value from settings where key='wallet_limits'"))["min"] == 20000
    assert await one(conn, "select count(*) from audit_log where target='wallet_limits'") == 1
    uid = await user_with_disclaimer(conn, clock, "new@x.test")
    await refused(svc.open_wallet(uid, 15000), 422,
                  "Amount must be between ₹20,000 and ₹1,00,00,000")
    arm_db_failure(svc)
    worse = dataclasses.replace(svc.settings,
                                wallet_limits=WalletLimits(30000, 10000000, (50000,)))
    with pytest.raises(SaveFailed):
        await svc.reconfigure(worse, admin, "wallet_limits")
    assert svc.settings.wallet_limits.min == 20000


async def test_reconfigure_mis_times_and_charges(svc, clock, admin):
    times = dataclasses.replace(svc.settings, mis_times=dataclasses.replace(
        svc.settings.mis_times, squareoff=dt.time(15, 5)))
    await refused(svc.reconfigure(times, admin, "mis_times"), 409,
                  "Change intraday times while the market is closed")
    clock.set(ist("2026-12-08 16:00"))
    await svc.reconfigure(times, admin, "mis_times")
    assert svc.session.squareoff == dt.time(15, 5)
    charges = dataclasses.replace(svc.settings, charges=dataclasses.replace(
        svc.settings.charges, intraday=dataclasses.replace(
            svc.settings.charges.intraday, brokerage_cap_inr=10.0)))
    state = svc.exchange.state
    await svc.reconfigure(charges, admin, "charges")
    assert svc.exchange._config.intraday.brokerage_cap_inr == 10.0
    assert svc.exchange.state is state


async def test_reconfigure_while_catching_up(svc, conn, clock, provider, hub, admin, learner):
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    before = await store.load_snapshot(conn)
    off = dataclasses.replace(again.settings, feed_enabled=False)
    await again.reconfigure(off, admin, "feed_enabled")  # the kill switch works in an outage
    assert again.feed_status()["enabled"] is False
    assert await one(conn, "select value from settings where key='feed_enabled'") is False
    assert await store.load_snapshot(conn) == before  # the gap start is not moved
    fewer = dataclasses.replace(again.settings, universe=again.settings.universe[:-1])
    await refused(again.reconfigure(fewer, admin, "universe"), 503, CATCHING_UP)


# --- read helpers --------------------------------------------------------------------------------

async def test_feed_status_counts_ticks_and_stale(svc, clock):
    status = svc.feed_status()
    assert status["enabled"] is True and status["provider"] == "fake"
    assert status["ticks_last_minute"] == 3
    assert status["last_tick_at"] == ist("2026-12-08 10:00").isoformat()
    assert status["requests_last_minute"] == 0 and status["request_limit_per_minute"] is None
    universe = sorted(svc.settings.universe)
    assert status["stale_symbols"] == [s for s in universe if s not in ("TCS", "INFY", "HAL")]
    svc.note_request()
    assert svc.feed_status()["requests_last_minute"] == 1
    clock.advance(61)
    status = svc.feed_status()
    assert status["ticks_last_minute"] == 0 and status["requests_last_minute"] == 0
    assert status["stale_symbols"] == universe
    clock.set(ist("2026-12-08 16:00"))
    assert svc.feed_status()["stale_symbols"] == []


async def test_market_lists_universe(svc, clock):
    m = svc.market()
    assert m["open"] is True and m["next_open"] == ist("2026-12-09 09:15").isoformat()
    by_symbol = {row["symbol"]: row for row in m["universe"]}
    assert len(by_symbol) == len(svc.settings.universe)
    assert by_symbol["TCS"] == {"symbol": "TCS", "ltp": 3900.0,
                                "at": clock.now().isoformat(), "stale": False}
    assert by_symbol["ITC"]["ltp"] is None and by_symbol["ITC"]["stale"] is True


async def test_candles_cached_per_symbol(svc, clock, provider):
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 09:15"), 3900, 3910, 3890, 3905, 7)])
    calls = []
    real = provider.get_intraday_candles

    async def counting(symbol, day, interval_minutes=1):
        calls.append((symbol, day))
        return await real(symbol, day, interval_minutes)

    provider.get_intraday_candles = counting
    first = await svc.candles("TCS", DAY)
    assert first == [{"t": ist("2026-12-08 09:15").isoformat(),
                      "o": 3900, "h": 3910, "l": 3890, "c": 3905}]
    clock.advance(30)
    assert await svc.candles("TCS", DAY) == first
    assert calls == [("TCS", DAY)]
    await svc.candles("INFY", DAY)
    assert len(calls) == 2
    clock.advance(31)
    await svc.candles("TCS", DAY)
    assert len(calls) == 3
    await refused(svc.candles("NOPE", DAY), 404, "Unknown symbol")


# --- fix round 1 -------------------------------------------------------------------------------

async def test_split_before_the_open_is_for_today(svc, clock, admin):
    clock.set(ist("2026-12-14 08:00"))  # a Monday, before the open
    await refused(svc.apply_split(admin, "TCS", "split", 2, 1, dt.date(2026, 12, 15)), 409,
                  "Apply this on the evening before the ex-date")
    out = await svc.apply_split(admin, "TCS", "split", 2, 1, dt.date(2026, 12, 14))
    assert out["action"]["ex_date"] == dt.date(2026, 12, 14)


async def test_long_catch_up_outage_replays_until_recovery(svc, conn, clock, provider, hub,
                                                           learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    set_fail(provider, True)
    clock.set(secs("2026-12-08 10:31", 5))
    assert await again.retry_catch_up() is False
    set_fail(provider, False)
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 10:40"), 3860, 3860, 3840, 3850, 0)])
    clock.set(secs("2026-12-08 10:45", 5))
    assert await again.retry_catch_up() is True
    assert again.live_from == ist("2026-12-08 10:45")
    assert await one(conn, "select filled_at from fills where order_id=%s",
                     order["id"]) == ist("2026-12-08 10:40")
    await again.on_tick("TCS", 3900.0, secs("2026-12-08 10:44", 30))  # before live_from
    assert again.exchange.state.last_ticks["TCS"].at == ist("2026-12-08 10:41")


async def test_gap_start_is_ist_whatever_the_db_zone(conn, provider, hub):
    clock = ManualClock(ist("2026-12-08 05:00"))  # 2026-12-07 23:30 UTC
    await restart(conn, clock, provider, hub)  # first start saves the empty snapshot
    await conn.execute("set local timezone = 'UTC'")
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    assert again._gap_start == ist("2026-12-08 05:00")
    assert again._gap_start.utcoffset() == dt.timedelta(hours=5, minutes=30)
    assert again._days(again._gap_start.date(), again.live_from.date()) == [DAY]


async def test_reconfigure_applies_only_the_named_key(svc, conn, clock, provider, hub, admin,
                                                      learner):
    clock.set(secs("2026-12-08 10:30", 20))
    again = await restart(conn, clock, provider, hub)
    universe = again.settings.universe
    sneaky = dataclasses.replace(again.settings, feed_enabled=False, universe=universe[:-1],
                                 invite_days=3)
    await again.reconfigure(sneaky, admin, "feed_enabled")
    assert again.settings.feed_enabled is False
    assert again.settings.universe == universe and again.settings.invite_days == 7
    assert await one(conn, "select value from settings where key='universe'") == list(universe)


async def test_remove_user_cancels_open_order_rows(svc, conn, clock, admin, learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    clock.advance(5)
    await svc.remove_user(learner, admin)
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "CANCELLED"
    assert await one(conn, "select updated_at from orders where id=%s",
                     order["id"]) == clock.now()
    assert await one(conn, "select count(*) from orders where user_id=%s and status='OPEN'",
                     learner) == 0


class GatedProvider(ScriptedProvider):
    """Each candles call waits for its own gate, opened by the test (in call order)."""

    def __init__(self, base: ScriptedProvider):
        super().__init__(base._ltp, base._candles)
        self.gates: list[asyncio.Event] = []
        self.waiting: list[asyncio.Event] = []

    async def get_intraday_candles(self, symbol, day, interval_minutes=1):
        gate, waiting = asyncio.Event(), asyncio.Event()
        self.gates.append(gate)
        self.waiting.append(waiting)
        waiting.set()
        await gate.wait()
        return await super().get_intraday_candles(symbol, day, interval_minutes)


async def test_concurrent_retries_never_skip_minutes(svc, conn, clock, provider, hub, learner):
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    set_candles(provider, "TCS", DAY, [Bar(ist("2026-12-08 10:32"), 3860, 3860, 3840, 3850, 0)])
    clock.set(secs("2026-12-08 10:30", 20))
    gated = GatedProvider(provider)
    again = await restart(conn, clock, gated, hub)
    clock.set(secs("2026-12-08 10:31", 5))
    first = asyncio.create_task(again.retry_catch_up())  # gap end 10:31
    await asyncio.wait_for(_waiting(gated, 0), 5)
    clock.set(secs("2026-12-08 10:33", 5))
    second = asyncio.create_task(again.retry_catch_up())  # moves live_from to 10:33
    await asyncio.wait_for(_waiting(gated, 1), 5)
    assert again.live_from == ist("2026-12-08 10:33")
    gated.gates[0].set()
    assert await first is False  # its gap ended before live_from: it must not finish catch-up
    assert again.catching_up
    gated.gates[1].set()
    assert await second is True
    assert not again.catching_up
    assert await one(conn, "select filled_at from fills where order_id=%s",
                     order["id"]) == ist("2026-12-08 10:32")


async def _waiting(gated: GatedProvider, i: int) -> None:
    while len(gated.waiting) <= i:
        await asyncio.sleep(0)
    await gated.waiting[i].wait()


async def test_failed_refusal_read_leaves_engine_unchanged(svc, conn, clock, learner):
    """cancel on a later day closes the earlier day in the engine; the DB read for a refusal
    must come before that, so a failed read changes nothing (no unsaved day-close rows)."""
    order, _ = await svc.place(learner, limit_buy("c1", "TCS", 1, 3850.0))  # stays OPEN
    clock.set(ist("2026-12-09 10:00"))
    arm_db_read_failure(svc)
    with pytest.raises(psycopg.OperationalError):
        await svc.cancel(learner, str(uuid.uuid4()))
    assert "2026-12-08" not in svc.exchange.state.closed_days
    assert svc.exchange.state.orders[order["id"]].status == Status.OPEN
    await refused(svc.cancel(learner, str(uuid.uuid4())), 404, "Order not found")
    # the earlier day was closed and saved with that call: rows and engine agree
    assert await one(conn, "select status from orders where id = %s", order["id"]) == "CANCELLED"
