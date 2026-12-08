"""Row-level security and constraints: a learner sees and writes only what the schema allows."""
import json
import uuid

import psycopg
import pytest

from tests.db.helpers import as_role, make_user

USER_TABLES = ("wallets", "orders", "fills", "positions", "holdings", "trades")


async def seed_wallet(conn, uid: str, active: bool = True) -> str:
    wid = str(uuid.uuid4())
    await conn.execute(
        "insert into wallets (id, user_id, start_amount, cash, blocked_cash, active)"
        " values (%s, %s, 100000, 100000, 0, %s)", [wid, uid, active])
    return wid


async def seed_order(conn, uid: str, wid: str, client_order_id: str | None = None,
                     status: str = "FILLED", square_off: bool = False) -> str:
    oid = str(uuid.uuid4())
    await conn.execute(
        "insert into orders (id, client_order_id, user_id, wallet_id, symbol, side, product, type,"
        " qty, limit_price, trigger_price, status, reject_reason, triggered, blocked_cash,"
        " square_off, seq, placed_at, updated_at)"
        " values (%s, %s, %s, %s, 'INFY', 'BUY', 'MIS', 'MARKET', 1, null, null, %s, null,"
        " false, 0, %s, 1, now(), now())",
        [oid, client_order_id or str(uuid.uuid4()), uid, wid, status, square_off])
    return oid


async def seed_wallet_order_fill_position_holding_trade(conn, uid: str) -> None:
    wid = await seed_wallet(conn, uid)
    oid = await seed_order(conn, uid, wid)
    fid = str(uuid.uuid4())
    await conn.execute(
        "insert into fills (id, order_id, user_id, wallet_id, symbol, side, product, qty, price,"
        " ltp_at_fill, charges, source, filled_at)"
        " values (%s, %s, %s, %s, 'INFY', 'BUY', 'MIS', 1, 1500, 1500, %s, 'live', now())",
        [fid, oid, uid, wid, json.dumps({"total": 1.5})])
    for table in ("positions", "holdings"):
        await conn.execute(
            f"insert into {table} (wallet_id, user_id, symbol, qty, avg_price)"
            " values (%s, %s, 'INFY', 1, 1500.1234)", [wid, uid])
    await conn.execute(
        "insert into trades (id, user_id, wallet_id, symbol, product, qty, buy_price, sell_price,"
        " buy_charges, sell_charges, charges, gross, net, sell_fill_id, buy_fill_id, opened_at,"
        " closed_at) values (%s, %s, %s, 'INFY', 'MIS', 1, 1500, 1510, 1.5, 1.6, %s, 10, 6.9,"
        " %s, %s, now(), now())",
        [str(uuid.uuid4()), uid, wid, json.dumps({"buy": 1.5, "sell": 1.6, "total": 3.1}), fid,
         fid])


async def test_learner_reads_only_own_rows(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    await seed_wallet_order_fill_position_holding_trade(conn, a)
    await seed_wallet_order_fill_position_holding_trade(conn, b)
    async with as_role(conn, "authenticated", a):
        for t in USER_TABLES:
            rows = await (await conn.execute(f"select user_id from {t}")).fetchall()
            assert rows and {str(r[0]) for r in rows} == {a}, t
        profiles = await (await conn.execute("select id from profiles")).fetchall()
        assert [str(r[0]) for r in profiles] == [a]


async def test_learner_without_uid_reads_nothing(conn):
    a = await make_user(conn, "a@x.test")
    await seed_wallet_order_fill_position_holding_trade(conn, a)
    async with as_role(conn, "authenticated"):
        for t in (*USER_TABLES, "profiles", "lesson_progress"):
            assert await (await conn.execute(f"select * from {t}")).fetchall() == [], t


@pytest.mark.parametrize("statement", [
    "insert into wallets (id, user_id, start_amount, cash, blocked_cash)"
    " values (gen_random_uuid(), auth.uid(), 1, 1, 0)",
    "update orders set status = 'FILLED'",
    "delete from fills",
    "update wallets set cash = cash + 1000000",
    "insert into profiles (id, name, role) values (auth.uid(), 'x', 'super_admin')",
    "update profiles set role = 'super_admin'",
    "insert into settings (key, value) values ('k', '1')",
    "delete from stock_days",
    "truncate trades",
])
async def test_learner_cannot_write_money_tables(conn, statement):
    a = await make_user(conn, "a@x.test")
    await seed_wallet_order_fill_position_holding_trade(conn, a)
    async with as_role(conn, "authenticated", a):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute(statement)
        # The savepoint rolled back; the role is still in force and the connection usable.
        rows = await (await conn.execute("select user_id from wallets")).fetchall()
        assert {str(r[0]) for r in rows} == {a}


async def test_lesson_progress_own_rows_only(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    upsert = ("insert into lesson_progress (user_id, lesson_slug, status, quiz_score)"
              " values (%s, %s, %s, %s) on conflict (user_id, lesson_slug)"
              " do update set status = excluded.status, quiz_score = excluded.quiz_score")
    await conn.execute(upsert, [b, "candles", "done", 100])  # as the owner role
    async with as_role(conn, "authenticated", a):
        await conn.execute(upsert, [a, "candles", "in_progress", None])
        await conn.execute(upsert, [a, "candles", "done", 80])
        rows = await (await conn.execute(
            "select user_id, lesson_slug, status, quiz_score from lesson_progress")).fetchall()
        assert [(str(r[0]), r[1], r[2], float(r[3])) for r in rows] == [
            (a, "candles", "done", 80.0)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            async with conn.transaction():
                await conn.execute(upsert, [b, "orders", "done", 50])
        cur = await conn.execute(
            "update lesson_progress set status = 'not_started' where user_id = %s", [b])
        assert cur.rowcount == 0  # b's row is invisible to a
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            async with conn.transaction():
                await conn.execute("update lesson_progress set user_id = %s", [b])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute("delete from lesson_progress")


@pytest.mark.parametrize("t", ["exchange_state", "invites", "audit_log", "outages",
                               "corporate_actions"])
async def test_learner_cannot_read_service_tables(conn, t):
    a = await make_user(conn, "a@x.test")
    async with as_role(conn, "authenticated", a):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute(f"select * from {t}")


async def test_migrations_table_not_exposed(conn):
    a = await make_user(conn, "a@x.test")
    for role, uid in (("authenticated", a), ("anon", None)):
        async with as_role(conn, role, uid):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                async with conn.transaction():
                    await conn.execute("select * from private.schema_migrations")


@pytest.mark.parametrize("t", ["orders", "profiles", "settings", "stock_days", "lesson_status",
                               "backend_endpoint", "lesson_progress"])
async def test_anon_reads_nothing(conn, t):
    async with as_role(conn, "anon"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute(f"select * from {t}")


async def test_settings_and_endpoint_readable(conn):
    a = await make_user(conn, "a@x.test")
    await conn.execute("insert into settings (key, value) values ('start_amount', '100000')")
    await conn.execute("insert into backend_endpoint (id, url) values (1, 'https://api.x.test')")
    await conn.execute("insert into stock_days (symbol, day, storage_path, bars)"
                       " values ('INFY', '2026-12-08', 'days/INFY/2026-12-08.json', 375)")
    await conn.execute(
        "insert into lesson_status (lesson_slug, status) values ('candles', 'draft')")
    async with as_role(conn, "authenticated", a):
        assert await (await conn.execute("select key, value from settings")).fetchall() == [
            ("start_amount", 100000)]
        assert await (await conn.execute("select url from backend_endpoint")).fetchall() == [
            ("https://api.x.test",)]
        assert len(await (await conn.execute("select * from stock_days")).fetchall()) == 1
        assert len(await (await conn.execute("select * from lesson_status")).fetchall()) == 1


async def test_client_order_id_unique_per_user(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    wa, wb = await seed_wallet(conn, a), await seed_wallet(conn, b)
    await seed_order(conn, a, wa, "client-1")
    with pytest.raises(psycopg.errors.UniqueViolation):
        async with conn.transaction():
            await seed_order(conn, a, wa, "client-1")
    await seed_order(conn, b, wb, "client-1")


async def test_square_off_id_may_repeat_a_user_id(conn):
    a = await make_user(conn, "a@x.test")
    wa = await seed_wallet(conn, a)
    await seed_order(conn, a, wa, "squareoff-X", status="REJECTED")
    await seed_order(conn, a, wa, "squareoff-X", status="FILLED", square_off=True)
    cur = await conn.execute(
        "select count(*) from orders where user_id = %s and client_order_id = 'squareoff-X'", [a])
    assert (await cur.fetchone())[0] == 2


async def test_bad_lesson_slug_refused(conn):
    a = await make_user(conn, "a@x.test")
    async with as_role(conn, "authenticated", a):
        with pytest.raises(psycopg.errors.CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "insert into lesson_progress (user_id, lesson_slug, status)"
                    " values (%s, 'Bad Slug!', 'done')", [a])


async def test_one_active_wallet_per_user(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    await seed_wallet(conn, a)
    await seed_wallet(conn, a, active=False)
    await seed_wallet(conn, b)
    with pytest.raises(psycopg.errors.UniqueViolation):
        async with conn.transaction():
            await seed_wallet(conn, a)


async def test_one_open_invite_per_email(conn):
    insert = ("insert into invites (email, name, expires_at, revoked, accepted_at)"
              " values (%s, 'N', now() + interval '7 days', %s, %s)")
    await conn.execute(insert, ["New@X.test", False, None])
    await conn.execute(insert, ["new@x.test", True, None])
    await conn.execute(insert, ["new@x.test", False, "2026-12-01"])
    with pytest.raises(psycopg.errors.UniqueViolation):
        async with conn.transaction():
            await conn.execute(insert, ["NEW@x.test", False, None])


async def test_deleting_auth_user_cascades(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    await seed_wallet_order_fill_position_holding_trade(conn, a)
    await seed_wallet_order_fill_position_holding_trade(conn, b)
    await conn.execute("insert into lesson_progress (user_id, lesson_slug, status)"
                       " values (%s, 'candles', 'done')", [a])
    await conn.execute(
        "insert into invites (email, name, user_id, created_by, expires_at, revoked)"
        " values ('a@x.test', 'A', %s, %s, now(), true)", [a, a])
    await conn.execute("update profiles set created_by = %s where id = %s", [a, b])
    await conn.execute("insert into audit_log (actor, action) values (%s, 'test')", [a])
    await conn.execute("delete from auth.users where id = %s", [a])
    for t in (*USER_TABLES, "lesson_progress"):
        cur = await conn.execute(f"select count(*) from {t} where user_id = %s", [a])
        assert (await cur.fetchone())[0] == 0, t
    cur = await conn.execute("select count(*) from profiles where id = %s", [a])
    assert (await cur.fetchone())[0] == 0
    cur = await conn.execute("select user_id, created_by, revoked from invites")
    assert await cur.fetchall() == [(None, None, True)]
    cur = await conn.execute("select created_by from profiles where id = %s", [b])
    assert await cur.fetchone() == (None,)
    cur = await conn.execute("select actor from audit_log")
    assert await cur.fetchall() == [(None,)]
    for t in USER_TABLES:  # b's rows untouched
        cur = await conn.execute(f"select count(*) from {t} where user_id = %s", [b])
        assert (await cur.fetchone())[0] == 1, t


@pytest.mark.parametrize("statement", [
    "insert into wallets (id, user_id, start_amount, cash, blocked_cash)"
    " values (gen_random_uuid(), %(a)s, 1, 1, 0)",
    "update wallets set cash = 0",
    "delete from wallets",
    "insert into lesson_progress (user_id, lesson_slug, status) values (%(a)s, 'x', 'done')",
    "update lesson_progress set status = 'done'",
    "delete from lesson_progress",
])
async def test_anon_cannot_write(conn, statement):
    a = await make_user(conn, "a@x.test")
    async with as_role(conn, "anon"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute(statement, {"a": a})


@pytest.mark.parametrize(("score", "ok"), [(None, True), (0, True), (100, True), (-0.01, False),
                                           (100.01, False)])
async def test_quiz_score_between_0_and_100(conn, score, ok):
    a = await make_user(conn, "a@x.test")
    insert = ("insert into lesson_progress (user_id, lesson_slug, status, quiz_score)"
              " values (%s, 'candles', 'done', %s)")
    if ok:
        await conn.execute(insert, [a, score])
    else:
        with pytest.raises(psycopg.errors.CheckViolation):
            async with conn.transaction():
                await conn.execute(insert, [a, score])


async def test_invite_role_checked(conn):
    insert = ("insert into invites (email, name, role, expires_at)"
              " values (%s, 'N', %s, now() + interval '7 days')")
    await conn.execute(insert, ["l@x.test", "learner"])
    await conn.execute(insert, ["s@x.test", "super_admin"])
    with pytest.raises(psycopg.errors.CheckViolation):
        async with conn.transaction():
            await conn.execute(insert, ["o@x.test", "owner"])
