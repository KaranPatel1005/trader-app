"""Catalog checks: after the migrations, the API roles hold exactly the intended privileges."""
import pytest

READABLE = {"profiles", "wallets", "orders", "fills", "positions", "holdings", "trades",
            "lesson_progress", "stock_days", "settings", "lesson_status", "backend_endpoint"}
ALL_TABLES = READABLE | {"invites", "corporate_actions", "audit_log", "outages", "exchange_state"}

# Every privilege anon, authenticated or PUBLIC (grantee 0) holds on a public table or sequence.
ACL_QUERY = """
select c.relname, c.relkind::text, coalesce(r.rolname, 'PUBLIC'), a.privilege_type
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
cross join lateral aclexplode(c.relacl) a
left join pg_roles r on r.oid = a.grantee
where n.nspname = 'public' and c.relkind in ('r', 'p', 'S', 'v', 'm')
  and (a.grantee = 0 or r.rolname in ('anon', 'authenticated'))
"""


async def test_every_public_table_has_rls(conn):
    cur = await conn.execute(
        "select c.relname, c.relrowsecurity from pg_class c"
        " join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'public' and c.relkind in ('r', 'p')")
    rows = dict(await cur.fetchall())
    assert set(rows) == ALL_TABLES
    assert all(rows.values()), [t for t, on in rows.items() if not on]


async def test_api_role_privileges_are_exactly_the_intended_ones(conn):
    got = {tuple(r) for r in await (await conn.execute(ACL_QUERY)).fetchall()}
    want = {(t, "r", "authenticated", "SELECT") for t in READABLE}
    want |= {("lesson_progress", "r", "authenticated", p) for p in ("INSERT", "UPDATE")}
    assert got == want


async def test_identity_sequences_exist_and_are_locked(conn):
    cur = await conn.execute(
        "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'public' and c.relkind = 'S'")
    assert (await cur.fetchone())[0] == 3  # corporate_actions, audit_log, outages
    # ACL_QUERY (previous test) covers sequences: none of them grant anything to the API roles.


@pytest.mark.parametrize("role", ["anon", "authenticated"])
async def test_objects_created_later_start_locked(conn, role):
    await conn.execute("create table public.zz_later (id bigint generated always as identity)")
    await conn.execute("create function public.zz_later_fn() returns int language sql"
                       " as 'select 1'")
    cur = await conn.execute(
        "select has_table_privilege(%(r)s, 'public.zz_later',"
        "   'select, insert, update, delete, truncate, references, trigger'),"
        " has_sequence_privilege(%(r)s, pg_get_serial_sequence('public.zz_later', 'id'),"
        "   'usage, select, update'),"
        " has_function_privilege(%(r)s, 'public.zz_later_fn()', 'execute')", {"r": role})
    assert await cur.fetchone() == (False, False, False)
