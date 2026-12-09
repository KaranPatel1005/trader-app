"""SQL reads and writes for the backend. Every function takes the connection first.

uuids go in and come out as str, numerics come out as float, so a row read back has the same
shape as the row dicts from rows.py. SQL text is fixed; values are always parameters.
"""
import datetime as dt
import uuid
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.auth.deps import User
from backend.db.database import Database
from backend.db.rows import RowSet


def _clean(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {k: str(v) if isinstance(v, uuid.UUID) else float(v) if isinstance(v, Decimal) else v
            for k, v in row.items()}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        return False
    return True


async def _one(conn: AsyncConnection, query: str, params) -> dict | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return _clean(await cur.fetchone())


# --- save: engine rows and the snapshot, in one transaction -------------------------------------

_UPSERT_WALLET = """
insert into wallets (id, user_id, start_amount, cash, blocked_cash, active)
values (%(id)s, %(user_id)s, %(start_amount)s, %(cash)s, %(blocked_cash)s, true)
on conflict (id) do update set start_amount = excluded.start_amount, cash = excluded.cash,
  blocked_cash = excluded.blocked_cash"""

_ORDER_COLUMNS = ("id", "client_order_id", "user_id", "wallet_id", "symbol", "side", "product",
                  "type", "qty", "limit_price", "trigger_price", "status", "reject_reason",
                  "triggered", "blocked_cash", "square_off", "seq", "placed_at", "updated_at")
_UPSERT_ORDER = (
    f"insert into orders ({', '.join(_ORDER_COLUMNS)})"
    f" values ({', '.join(f'%({c})s' for c in _ORDER_COLUMNS)})"
    " on conflict (id) do update set "
    + ", ".join(f"{c} = excluded.{c}" for c in _ORDER_COLUMNS if c != "id"))

_INSERT_FILL = """
insert into fills (id, order_id, user_id, wallet_id, symbol, side, product, qty, price,
  ltp_at_fill, charges, source, filled_at)
values (%(id)s, %(order_id)s, %(user_id)s, %(wallet_id)s, %(symbol)s, %(side)s, %(product)s,
  %(qty)s, %(price)s, %(ltp_at_fill)s, %(charges)s, %(source)s, %(filled_at)s)"""

_INSERT_TRADE = """
insert into trades (id, user_id, wallet_id, symbol, product, qty, buy_price, sell_price,
  buy_charges, sell_charges, charges, gross, net, sell_fill_id, buy_fill_id, opened_at, closed_at)
values (%(id)s, %(user_id)s, %(wallet_id)s, %(symbol)s, %(product)s, %(qty)s, %(buy_price)s,
  %(sell_price)s, %(buy_charges)s, %(sell_charges)s, %(charges)s, %(gross)s, %(net)s,
  %(sell_fill_id)s, %(buy_fill_id)s, %(opened_at)s, %(closed_at)s)"""

# Table names are fixed strings chosen here, never values.
_BOOK_SQL = {
    table: (
        f"delete from {table} where wallet_id = %s and symbol = %s",
        (f"insert into {table} (wallet_id, user_id, symbol, qty, avg_price, updated_at)"
         " values (%(wallet_id)s, %(user_id)s, %(symbol)s, %(qty)s, %(avg_price)s, %(updated_at)s)"
         " on conflict (wallet_id, symbol) do update set qty = excluded.qty,"
         " avg_price = excluded.avg_price, updated_at = excluded.updated_at"))
    for table in ("positions", "holdings")}

_UPSERT_STATE = """
insert into exchange_state (id, version, state, saved_at) values (1, %s, %s, %s)
on conflict (id) do update set version = excluded.version, state = excluded.state,
  saved_at = excluded.saved_at"""


async def save(conn: AsyncConnection, rows: RowSet, snapshot: dict, saved_at: dt.datetime) -> None:
    """Write one call's rows and the engine snapshot atomically. Foreign-key order: wallets,
    orders, fills, positions, holdings, trades. A new wallet is inserted active; an upsert never
    touches `active` or `archived_at`, so a caller replacing a wallet archives the old one in
    the same transaction before calling this."""
    async with conn.transaction(), conn.cursor() as cur:
        if rows.wallets:
            await cur.executemany(_UPSERT_WALLET, rows.wallets)
        if rows.orders:
            await cur.executemany(_UPSERT_ORDER, rows.orders)
        if rows.fills:
            await cur.executemany(_INSERT_FILL,
                                  [{**f, "charges": Jsonb(f["charges"])} for f in rows.fills])
        for table, upserts, deletes in (
                ("positions", rows.positions_upsert, rows.positions_delete),
                ("holdings", rows.holdings_upsert, rows.holdings_delete)):
            delete_sql, upsert_sql = _BOOK_SQL[table]
            if deletes:
                await cur.executemany(delete_sql, deletes)
            if upserts:
                await cur.executemany(upsert_sql,
                                      [{**r, "updated_at": saved_at} for r in upserts])
        if rows.trades:
            await cur.executemany(_INSERT_TRADE,
                                  [{**t, "charges": Jsonb(t["charges"])} for t in rows.trades])
        await cur.execute(_UPSERT_STATE, [snapshot["version"], Jsonb(snapshot), saved_at])


async def load_snapshot(conn: AsyncConnection) -> tuple[dict, dt.datetime] | None:
    cur = await conn.execute("select state, saved_at from exchange_state where id = 1")
    row = await cur.fetchone()
    return None if row is None else (row[0], row[1])


# --- orders, profiles, wallets ------------------------------------------------------------------

async def find_order(conn: AsyncConnection, user_id: str, client_order_id: str) -> dict | None:
    if not _is_uuid(user_id):
        return None
    return await _one(conn, "select * from orders where user_id = %s and client_order_id = %s"
                            " and not square_off", [user_id, client_order_id])


async def get_order(conn: AsyncConnection, order_id: str) -> dict | None:
    if not _is_uuid(order_id):
        return None
    return await _one(conn, "select * from orders where id = %s", [order_id])


async def get_profile(conn: AsyncConnection, user_id: str) -> User | None:
    if not _is_uuid(user_id):
        return None
    row = await _one(conn, "select id, email, name, role, disabled, disclaimer_accepted_at"
                           " from profiles where id = %s", [user_id])
    return None if row is None else User(**row)


async def set_disclaimer(conn: AsyncConnection, user_id: str, at: dt.datetime) -> None:
    """Record the first acceptance only: a repeat call keeps the first time."""
    await conn.execute("update profiles set disclaimer_accepted_at = %s"
                       " where id = %s and disclaimer_accepted_at is null", [at, user_id])
    await conn.execute("update invites set accepted_at = %s"
                       " where user_id = %s and accepted_at is null", [at, user_id])


async def active_wallet(conn: AsyncConnection, user_id: str) -> dict | None:
    return await _one(conn, "select * from wallets where user_id = %s and active", [user_id])


async def reset_count(conn: AsyncConnection, user_id: str) -> int:
    cur = await conn.execute("select count(*) from wallets where user_id = %s and not active",
                             [user_id])
    return (await cur.fetchone())[0]


async def archive_wallet(conn: AsyncConnection, wallet_id: str, at: dt.datetime) -> None:
    await conn.execute("update wallets set active = false, archived_at = %s where id = %s",
                       [at, wallet_id])


async def deactivate_user(conn: AsyncConnection, user_id: str, at: dt.datetime) -> None:
    """Disable the profile and archive every active wallet of the user."""
    await conn.execute("update profiles set disabled = true where id = %s", [user_id])
    await conn.execute("update wallets set active = false, archived_at = %s"
                       " where user_id = %s and active", [at, user_id])


async def cancel_open_orders(conn: AsyncConnection, user_id: str, at: dt.datetime) -> None:
    """Mark every OPEN order row of the user CANCELLED (the engine dropped them on remove)."""
    await conn.execute("update orders set status = 'CANCELLED', blocked_cash = 0,"
                       " updated_at = %s where user_id = %s and status = 'OPEN'", [at, user_id])


# --- admin and housekeeping writes --------------------------------------------------------------

async def save_setting(conn: AsyncConnection, key: str, value, actor: str | None,
                       at: dt.datetime) -> None:
    """Upsert one settings row; `value` must be JSON-safe (AppSettings.to_json)."""
    await conn.execute(
        "insert into settings (key, value, updated_by, updated_at) values (%s, %s, %s, %s)"
        " on conflict (key) do update set value = excluded.value,"
        " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
        [key, Jsonb(value), actor, at])


async def corporate_action_on(conn: AsyncConnection, symbol: str, ex_date: dt.date) -> str | None:
    """The kind of an action already recorded for `symbol` on `ex_date`, or None."""
    cur = await conn.execute(
        "select kind from corporate_actions where symbol = %s and ex_date = %s"
        " order by id limit 1", [symbol, ex_date])
    row = await cur.fetchone()
    return row[0] if row else None


async def record_corporate_action(conn: AsyncConnection, symbol: str, kind: str, num: int,
                                  den: int, ex_date: dt.date, actor: str | None,
                                  at: dt.datetime) -> dict:
    """Insert a corporate_actions row and return it."""
    return await _one(
        conn,
        "insert into corporate_actions (symbol, kind, ratio_num, ratio_den, ex_date, applied_by,"
        " applied_at) values (%s, %s, %s, %s, %s, %s, %s) returning *",
        [symbol, kind, num, den, ex_date, actor, at])


async def audit(conn: AsyncConnection, actor: str | None, action: str, target: str | None,
                details: dict) -> None:
    await conn.execute(
        "insert into audit_log (actor, action, target, details) values (%s, %s, %s, %s)",
        [actor, action, target, Jsonb(details)])


async def _all(conn: AsyncConnection, query: str, params) -> list[dict]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return [_clean(r) for r in await cur.fetchall()]


# --- admin: invites and users -------------------------------------------------------------------

_OPEN_INVITE = "not revoked and accepted_at is null"


async def open_invite_exists(conn: AsyncConnection, email: str) -> bool:
    """An invite for the email (any case) that is neither accepted nor revoked."""
    cur = await conn.execute(
        f"select exists (select 1 from invites where lower(email) = lower(%s) and {_OPEN_INVITE})",
        [email])
    return (await cur.fetchone())[0]


async def insert_invite(conn: AsyncConnection, email: str, name: str, role: str, user_id: str,
                        actor: str | None, at: dt.datetime, expires_at: dt.datetime) -> dict:
    return await _one(
        conn,
        "insert into invites (email, name, role, user_id, created_by, created_at, expires_at)"
        " values (%s, %s, %s, %s, %s, %s, %s) returning *",
        [email, name, role, user_id, actor, at, expires_at])


async def upsert_invited_profile(conn: AsyncConnection, user_id: str, name: str, email: str,
                                 role: str, actor: str | None) -> None:
    await conn.execute(
        "insert into profiles (id, name, email, role, created_by) values (%s, %s, %s, %s, %s)"
        " on conflict (id) do update set name = excluded.name, email = excluded.email,"
        " role = excluded.role, created_by = excluded.created_by",
        [user_id, name, email, role, actor])


async def get_invite(conn: AsyncConnection, invite_id: str) -> dict | None:
    if not _is_uuid(invite_id):
        return None
    return await _one(conn, "select * from invites where id = %s", [invite_id])


async def open_invites(conn: AsyncConnection) -> list[dict]:
    return await _all(conn, f"select * from invites where {_OPEN_INVITE}"
                            " order by created_at desc, id", [])


async def revoke_invite(conn: AsyncConnection, invite_id: str) -> dict | None:
    return await _one(conn, "update invites set revoked = true where id = %s returning *",
                      [invite_id])


async def update_invite_link(conn: AsyncConnection, invite_id: str, user_id: str,
                             expires_at: dt.datetime | None) -> dict:
    return await _one(
        conn, "update invites set user_id = %s, expires_at = coalesce(%s, expires_at)"
              " where id = %s returning *", [user_id, expires_at, invite_id])


async def revoke_user_invites(conn: AsyncConnection, user_id: str) -> list[dict]:
    """Revoke every open invite of the user; return the revoked rows."""
    return await _all(conn, f"update invites set revoked = true where user_id = %s"
                            f" and {_OPEN_INVITE} returning *", [user_id])


async def open_invite_for(conn: AsyncConnection, email: str, role: str) -> dict | None:
    return await _one(conn, f"select * from invites where lower(email) = lower(%s)"
                            f" and role = %s and {_OPEN_INVITE}", [email, role])


async def auth_user_referenced(conn: AsyncConnection, user_id: str) -> bool:
    """Whether a committed invite or profile refers to the auth user."""
    cur = await conn.execute(
        "select exists (select 1 from invites where user_id = %s)"
        " or exists (select 1 from profiles where id = %s)", [user_id, user_id])
    return (await cur.fetchone())[0]


async def super_admin_exists(conn: AsyncConnection) -> bool:
    cur = await conn.execute("select exists (select 1 from profiles where role = 'super_admin')")
    return (await cur.fetchone())[0]


async def set_disabled(conn: AsyncConnection, user_id: str, disabled: bool) -> None:
    await conn.execute("update profiles set disabled = %s where id = %s", [disabled, user_id])


_PROFILE_COLUMNS = ("p.id, p.name, p.email, p.role, p.disabled, p.created_by,"
                    " p.disclaimer_accepted_at, p.created_at")


async def profile_row(conn: AsyncConnection, user_id: str) -> dict | None:
    """The whole profiles row (the admin view), or None."""
    if not _is_uuid(user_id):
        return None
    return await _one(conn, f"select {_PROFILE_COLUMNS} from profiles p where p.id = %s",
                      [user_id])


async def admin_users(conn: AsyncConnection) -> list[dict]:
    """Every profile with its active wallet's money (None columns when it has none), how many
    wallets it has reset away and how many OPEN orders it has."""
    return await _all(
        conn,
        f"select {_PROFILE_COLUMNS}, w.id as wallet_id, w.cash, w.blocked_cash, w.start_amount,"
        " (select count(*) from wallets x where x.user_id = p.id and not x.active)"
        " as reset_count,"
        " (select count(*) from orders o where o.user_id = p.id and o.status = 'OPEN')"
        " as open_orders"
        " from profiles p left join wallets w on w.user_id = p.id and w.active"
        " order by p.created_at, p.id", [])


async def user_wallets(conn: AsyncConnection, user_id: str) -> list[dict]:
    return await _all(conn, "select * from wallets where user_id = %s order by created_at, id",
                      [user_id])


async def latest_orders(conn: AsyncConnection, user_id: str, limit: int) -> list[dict]:
    return await _all(conn, "select * from orders where user_id = %s"
                            " order by placed_at desc, seq desc limit %s", [user_id, limit])


async def user_book(conn: AsyncConnection, table: str, user_id: str) -> list[dict]:
    """The user's positions or holdings (table is one of those two fixed names)."""
    if table not in _BOOK_SQL:
        raise ValueError(f"Unknown book table {table!r}")
    return await _all(conn, f"select * from {table} where user_id = %s order by symbol, wallet_id",
                      [user_id])


async def lesson_progress(conn: AsyncConnection, user_id: str) -> list[dict]:
    return await _all(conn, "select * from lesson_progress where user_id = %s"
                            " order by lesson_slug", [user_id])


async def record_outage(conn: AsyncConnection, started_at: dt.datetime, ended_at: dt.datetime,
                        symbols: list[str], caught_up_at: dt.datetime | None,
                        problems: str | None) -> None:
    await conn.execute(
        "insert into outages (started_at, ended_at, symbols, caught_up_at, problems)"
        " values (%s, %s, %s, %s, %s)",
        [started_at, ended_at, list(symbols), caught_up_at, problems])


# --- admin: lessons, audit and outages ----------------------------------------------------------

async def lesson_statuses(conn: AsyncConnection) -> list[dict]:
    """Every slug in lesson_status or lesson_progress with its status ('draft' when it has no
    lesson_status row) and how many learners are done with it, by slug."""
    return await _all(
        conn,
        "select s.lesson_slug, coalesce(ls.status, 'draft') as status,"
        " (select count(*) from lesson_progress p where p.lesson_slug = s.lesson_slug"
        "  and p.status = 'done') as done_count"
        " from (select lesson_slug from lesson_status"
        "       union select lesson_slug from lesson_progress) s"
        " left join lesson_status ls on ls.lesson_slug = s.lesson_slug"
        " order by s.lesson_slug", [])


async def set_lesson_status(conn: AsyncConnection, slug: str, status: str, actor: str | None,
                            at: dt.datetime) -> dict:
    return await _one(
        conn,
        "insert into lesson_status (lesson_slug, status, changed_by, changed_at)"
        " values (%s, %s, %s, %s) on conflict (lesson_slug) do update set"
        " status = excluded.status, changed_by = excluded.changed_by,"
        " changed_at = excluded.changed_at returning *",
        [slug, status, actor, at])


async def audit_rows(conn: AsyncConnection, limit: int) -> list[dict]:
    return await _all(conn, "select * from audit_log order by at desc, id desc limit %s",
                      [limit])


async def outages(conn: AsyncConnection, limit: int) -> list[dict]:
    return await _all(conn, "select * from outages order by started_at desc, id desc limit %s",
                      [limit])


async def set_endpoint(conn: AsyncConnection, url: str, at: dt.datetime) -> None:
    await conn.execute(
        "insert into backend_endpoint (id, url, updated_at) values (1, %s, %s)"
        " on conflict (id) do update set url = excluded.url, updated_at = excluded.updated_at",
        [url, at])


class PgProfiles:
    """The auth ProfileSource, read from the profiles table."""

    def __init__(self, db: Database):
        self._db = db

    async def get(self, user_id: str) -> User | None:
        async with self._db.connection() as conn:
            return await get_profile(conn, user_id)


# --- the day saver: traded (symbol, IST day) pairs and saved files ------------------------------

async def pending_stock_days(conn: AsyncConnection, since: dt.date,
                             until: dt.date) -> list[tuple[str, dt.date]]:
    """Each distinct (symbol, IST day) with a fill on a day in [since, until] and no stock_days
    row yet, by day then symbol."""
    cur = await conn.execute(
        "select distinct f.symbol, (f.filled_at at time zone 'Asia/Kolkata')::date as day"
        " from fills f"
        " where (f.filled_at at time zone 'Asia/Kolkata')::date between %s and %s"
        " and not exists (select 1 from stock_days s where s.symbol = f.symbol"
        "  and s.day = (f.filled_at at time zone 'Asia/Kolkata')::date)"
        " order by day, f.symbol", [since, until])
    return [(symbol, day) for symbol, day in await cur.fetchall()]


async def insert_stock_day(conn: AsyncConnection, symbol: str, day: dt.date, storage_path: str,
                           bars: int, at: dt.datetime) -> None:
    await conn.execute(
        "insert into stock_days (symbol, day, storage_path, bars, saved_at)"
        " values (%s, %s, %s, %s, %s) on conflict (symbol, day) do nothing",
        [symbol, day, storage_path, bars, at])


async def get_stock_day_path(conn: AsyncConnection, symbol: str, day: dt.date) -> str | None:
    """The stored `storage_path` of a saved (symbol, day), or None."""
    row = await _one(conn, "select storage_path from stock_days where symbol = %s and day = %s",
                     [symbol, day])
    return None if row is None else row["storage_path"]
