"""The store: engine rows and snapshot saved in one transaction, and the reads the service needs."""
import dataclasses
import datetime as dt
import uuid

import psycopg
import pytest

from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.db.rows import rows_from_changes
from backend.exchange import Exchange, PriceTick, state_to_dict
from backend.exchange.models import ExchangeConfig, OrderRequest, OrderType, Product, Side
from backend.settings_store import DEFAULTS, load_settings
from engine.calendar import SessionClock, load_holidays
from tests.db.helpers import make_user
from tests.helpers import ist

T0 = ist("2026-12-08 10:00")


def new_exchange() -> Exchange:
    ex = Exchange(ExchangeConfig(frozenset({"TCS"})), SessionClock(load_holidays()),
                  lambda prefix: str(uuid.uuid4()))
    ex.on_tick(PriceTick("TCS", 3900.0, T0))
    return ex


def req(uid, wid, side, cid, type_=OrderType.MARKET, limit=None):
    return OrderRequest(uid, wid, cid, "TCS", side, Product.MIS, type_, 10, limit_price=limit)


async def save(conn, ex, changes, at=T0):
    await store.save(conn, rows_from_changes(changes, ex.state), state_to_dict(ex.state), at)


async def count(conn, table, where="true", params=()):
    cur = await conn.execute(f"select count(*) from {table} where {where}", params)
    return (await cur.fetchone())[0]


async def wallet_and_buy(conn):
    """A user with a saved wallet and a filled MIS buy of 10 TCS."""
    uid = await make_user(conn, f"{uuid.uuid4()}@x.test")
    ex = new_exchange()
    ch = ex.open_wallet(uid, 100000, T0)
    wid = ch.wallets[0].id
    ch = ch.merge(ex.place(req(uid, wid, Side.BUY, "b1"), T0.replace(second=1)))
    ch = ch.merge(ex.on_tick(PriceTick("TCS", 3900.0, T0.replace(second=5))))
    await save(conn, ex, ch)
    return uid, wid, ex


async def test_save_and_load_snapshot(conn):
    assert await store.load_snapshot(conn) is None
    _uid, wid, ex = await wallet_and_buy(conn)
    snap, saved_at = await store.load_snapshot(conn)
    assert snap == state_to_dict(ex.state) and saved_at == T0
    assert await count(conn, "fills", "wallet_id = %s", [wid]) == 1
    cur = await conn.execute("select qty, avg_price::float from positions where wallet_id = %s",
                             [wid])
    assert await cur.fetchall() == [(10, round(ex.state.positions[(wid, "TCS")].avg_price, 4))]
    later = T0 + dt.timedelta(minutes=1)
    await save(conn, ex, ex.on_tick(PriceTick("TCS", 3905.0, later)), at=later)
    assert (await store.load_snapshot(conn))[1] == later
    assert await count(conn, "exchange_state") == 1


async def test_save_new_wallet_and_its_order_in_one_rowset(conn):
    uid = await make_user(conn, "w@x.test")
    ex = new_exchange()
    ch = ex.open_wallet(uid, 100000, T0)
    wid = ch.wallets[0].id
    ch = ch.merge(ex.place(req(uid, wid, Side.BUY, "c1"), T0.replace(second=1)))
    rows = rows_from_changes(ch, ex.state)
    assert rows.wallets and rows.orders
    await store.save(conn, rows, state_to_dict(ex.state), T0)
    wallet = await store.active_wallet(conn, uid)
    assert wallet["id"] == wid and wallet["active"] is True and wallet["archived_at"] is None
    assert wallet["cash"] == 100000.0
    assert await count(conn, "orders", "wallet_id = %s", [wid]) == 1


async def test_save_upserts_status_change(conn):
    uid = await make_user(conn, "s@x.test")
    ex = new_exchange()
    ch = ex.open_wallet(uid, 100000, T0)
    wid = ch.wallets[0].id
    ch = ch.merge(ex.place(req(uid, wid, Side.BUY, "lim", OrderType.LIMIT, 3800.0), T0))
    order_id = ch.result.id
    await save(conn, ex, ch)
    assert (await store.active_wallet(conn, uid))["blocked_cash"] > 0
    await save(conn, ex, ex.cancel(order_id, uid, T0.replace(second=30)))
    cur = await conn.execute("select status from orders where client_order_id = 'lim'")
    assert await cur.fetchall() == [("CANCELLED",)]
    assert (await store.active_wallet(conn, uid))["blocked_cash"] == 0


async def test_save_deletes_emptied_position(conn):
    uid, wid, ex = await wallet_and_buy(conn)
    ch = ex.place(req(uid, wid, Side.SELL, "s1"), T0.replace(second=10))
    ch = ch.merge(ex.on_tick(PriceTick("TCS", 3910.0, T0.replace(second=15))))
    await save(conn, ex, ch)
    assert await count(conn, "positions", "wallet_id = %s", [wid]) == 0
    assert await count(conn, "fills", "wallet_id = %s", [wid]) == 2
    cur = await conn.execute(
        "select t.qty, t.buy_fill_id, f.side from trades t join fills f on f.id = t.sell_fill_id"
        " where t.wallet_id = %s", [wid])
    (qty, buy_fill_id, side), = await cur.fetchall()
    assert qty == 10 and side == "SELL"
    assert await count(conn, "fills", "id::text = %s and side = 'BUY'", [buy_fill_id]) == 1


async def test_save_is_atomic(conn):
    uid = await make_user(conn, "a@x.test")
    ex = new_exchange()
    ch = ex.open_wallet(uid, 100000, T0)
    wid = ch.wallets[0].id
    ch = ch.merge(ex.place(req(uid, wid, Side.BUY, "c1"), T0.replace(second=1)))
    ch = ch.merge(ex.on_tick(PriceTick("TCS", 3900.0, T0.replace(second=5))))
    rows = rows_from_changes(ch, ex.state)
    rows.fills = [{**rows.fills[0], "order_id": str(uuid.uuid4())}]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        async with conn.transaction():
            await store.save(conn, rows, state_to_dict(ex.state), T0)
    assert await count(conn, "wallets", "id = %s", [wid]) == 0
    assert await count(conn, "orders", "wallet_id = %s", [wid]) == 0
    assert await store.load_snapshot(conn) is None


async def test_archive_then_save_new_wallet(conn):
    uid = await make_user(conn, "r@x.test")
    ex = new_exchange()
    ch = ex.open_wallet(uid, 100000, T0)
    old = ch.wallets[0].id
    await save(conn, ex, ch)
    assert ex.retire_wallet(old) is None
    ch = ex.open_wallet(uid, 50000, T0.replace(second=30))
    new = ch.wallets[0].id
    with pytest.raises(psycopg.errors.UniqueViolation):
        async with conn.transaction():
            await save(conn, ex, ch)  # the old wallet is still active
    at = T0.replace(second=30)
    async with conn.transaction():
        await store.archive_wallet(conn, old, at)
        await save(conn, ex, ch, at=at)
    assert (await store.active_wallet(conn, uid))["id"] == new
    assert await store.reset_count(conn, uid) == 1
    cur = await conn.execute("select active, archived_at from wallets where id = %s", [old])
    assert await cur.fetchone() == (False, at)
    # an upsert of the archived wallet never reactivates it
    await store.save(conn, dataclasses.replace(rows_from_changes(ch, ex.state), wallets=[
        {"id": old, "user_id": uid, "start_amount": 100000, "cash": 1, "blocked_cash": 0}]),
        state_to_dict(ex.state), at)
    cur = await conn.execute("select active, archived_at, cash from wallets where id = %s", [old])
    assert await cur.fetchone() == (False, at, 1)


async def test_find_order_by_client_id(conn):
    uid, wid, ex = await wallet_and_buy(conn)
    found = await store.find_order(conn, uid, "b1")
    assert found["client_order_id"] == "b1" and found["status"] == "FILLED"
    assert isinstance(found["id"], str) and found["user_id"] == uid and found["wallet_id"] == wid
    assert found["qty"] == 10 and found["square_off"] is False
    assert await store.get_order(conn, found["id"]) == found
    assert await store.find_order(conn, uid, "missing") is None
    assert await store.get_order(conn, str(uuid.uuid4())) is None
    assert await store.get_order(conn, "not-a-uuid") is None
    rows = rows_from_changes(ex.on_tick(PriceTick("TCS", 3900.0, T0.replace(second=6))), ex.state)
    rows.orders = [{**found, "id": str(uuid.uuid4()), "client_order_id": "sq", "square_off": True}]
    await store.save(conn, rows, state_to_dict(ex.state), T0)
    assert await store.find_order(conn, uid, "sq") is None


async def test_set_disclaimer_marks_invite_accepted(conn):
    uid = await make_user(conn, "d@x.test")
    other = await make_user(conn, "o@x.test")
    for user, email in ((uid, "d@x.test"), (other, "o@x.test")):
        await conn.execute(
            "insert into invites (email, name, user_id, expires_at) values (%s, 'I', %s,"
            " now() + interval '7 days')", [email, user])
    assert (await store.get_profile(conn, uid)).disclaimer_accepted_at is None
    await store.set_disclaimer(conn, uid, T0)
    assert (await store.get_profile(conn, uid)).disclaimer_accepted_at == T0
    cur = await conn.execute("select user_id::text, accepted_at from invites order by user_id")
    assert dict(await cur.fetchall()) == {uid: T0, other: None}


async def test_profiles_and_deactivate_user(conn):
    uid = await make_user(conn, "p@x.test", name="Pat")
    profiles = store.PgProfiles(ConnectionDatabase(conn))
    user = await profiles.get(uid)
    assert (user.id, user.email, user.name, user.role, user.disabled) == \
        (uid, "p@x.test", "Pat", "learner", False)
    assert await profiles.get(str(uuid.uuid4())) is None
    assert await profiles.get("not-a-uuid") is None
    ex = new_exchange()
    await save(conn, ex, ex.open_wallet(uid, 100000, T0))
    await store.deactivate_user(conn, uid, T0)
    assert (await profiles.get(uid)).disabled is True
    assert await store.active_wallet(conn, uid) is None
    assert await store.reset_count(conn, uid) == 1


async def test_connection_database_transaction_is_a_savepoint(conn):
    db = ConnectionDatabase(conn)
    with pytest.raises(RuntimeError):
        async with db.transaction() as c:
            await store.set_endpoint(c, "https://a.test", T0)
            raise RuntimeError("boom")
    async with db.connection() as c:
        assert await count(c, "backend_endpoint") == 0


async def test_admin_writes(conn):
    admin = await make_user(conn, "admin@x.test", role="super_admin")
    await store.save_setting(conn, "invite_days", 10, admin, T0)
    await store.save_setting(conn, "invite_days", 12, admin, T0.replace(second=1))
    cur = await conn.execute("select value, updated_by::text, updated_at from settings")
    assert await cur.fetchall() == [(12, admin, T0.replace(second=1))]
    action = await store.record_corporate_action(conn, "TCS", "split", 2, 1, dt.date(2026, 12, 9),
                                                 admin, T0)
    assert (action["symbol"], action["kind"], action["ratio_num"], action["ratio_den"],
            action["ex_date"], action["applied_by"], action["applied_at"]) == \
        ("TCS", "split", 2, 1, dt.date(2026, 12, 9), admin, T0)
    await store.audit(conn, admin, "settings.update", "invite_days", {"value": 12})
    await store.audit(conn, None, "system", None, {})
    cur = await conn.execute("select actor::text, action, target, details from audit_log order by id")
    assert await cur.fetchall() == [(admin, "settings.update", "invite_days", {"value": 12}),
                                    (None, "system", None, {})]
    await store.record_outage(conn, T0, T0.replace(minute=5), ["TCS"], None, "Timeout")
    cur = await conn.execute("select symbols, caught_up_at, problems from outages")
    assert await cur.fetchall() == [(["TCS"], None, "Timeout")]
    await store.set_endpoint(conn, "https://a.test", T0)
    await store.set_endpoint(conn, "https://b.test", T0.replace(second=1))
    cur = await conn.execute("select url, updated_at from backend_endpoint")
    assert await cur.fetchall() == [("https://b.test", T0.replace(second=1))]


async def test_load_settings_inserts_defaults_once(conn):
    s = await load_settings(conn)
    assert {k: s.to_json(k) for k in DEFAULTS} == DEFAULTS
    assert await count(conn, "settings") == len(DEFAULTS)
    await store.save_setting(conn, "invite_days", 14, None, T0)
    s2 = await load_settings(conn)
    assert s2.invite_days == 14 and s2.feed_enabled is True
    assert await count(conn, "settings") == len(DEFAULTS)
