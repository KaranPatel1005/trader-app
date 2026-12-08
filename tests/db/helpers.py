"""Helpers for tests/db: users, running SQL as a Supabase API role, and the shared
ExchangeService helpers (Tasks 9-13; their fixtures are in conftest.py)."""
import asyncio
import datetime as dt
import json
import uuid
from contextlib import asynccontextmanager

import psycopg
from psycopg import sql

from backend.db.database import Database
from backend.events import Hub
from backend.market.provider import Quote
from engine.core import Bar


async def make_user(conn, email: str, role: str = "learner", name: str = "Test") -> str:
    """An auth.users row plus its profiles row; returns the user id as a str."""
    uid = str(uuid.uuid4())
    await conn.execute(
        "insert into auth.users (instance_id, id, aud, role, email, created_at, updated_at)"
        " values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated',"
        " %s, now(), now())", [uid, email])
    await conn.execute("insert into profiles (id, name, email, role) values (%s, %s, %s, %s)",
                       [uid, name, email, role])
    return uid


@asynccontextmanager
async def as_role(conn, role: str, uid: str | None = None):
    """Run the block as `role` with JWT claims for `uid`, inside its own savepoint. Rolling the
    savepoint back undoes SET LOCAL even when the transaction aborted, so no reset is needed."""
    claims = {"role": role} if uid is None else {"role": role, "sub": uid}
    async with conn.transaction(force_rollback=True):
        await conn.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        await conn.execute("select set_config('request.jwt.claims', %s, true)",
                           [json.dumps(claims)])
        yield


# --- shared ExchangeService helpers ------------------------------------------------------------

class ScriptedProvider:
    """A MarketDataProvider the test scripts: prices from `_ltp`, candles from
    `_candles[(symbol, day)]`, and every method raises ConnectionError while `_fail` is set."""

    def __init__(self, ltp: dict[str, float] | None = None,
                 candles: dict[tuple[str, dt.date], list[Bar]] | None = None):
        self._ltp: dict[str, float] = dict(ltp or {})
        self._candles: dict[tuple[str, dt.date], list[Bar]] = dict(candles or {})
        self._fail = False
        self._ltp_calls: list[list[str]] = []

    def _check(self) -> None:
        if self._fail:
            raise ConnectionError("scripted provider failure")

    async def get_ltp(self, symbols: list[str]) -> dict[str, float]:
        self._check()
        self._ltp_calls.append(list(symbols))
        return {s: self._ltp[s] for s in symbols if s in self._ltp}

    async def get_quote(self, symbol: str) -> Quote:
        self._check()
        ltp = self._ltp[symbol]
        return Quote(symbol, ltp, ltp, ltp, ltp, ltp, dt.datetime.now(dt.UTC))

    async def get_intraday_candles(self, symbol: str, day: dt.date,
                                   interval_minutes: int = 1) -> list[Bar]:
        self._check()
        return list(self._candles.get((symbol, day), []))


def set_ltp(p: ScriptedProvider, prices: dict[str, float] | None = None, **kw: float) -> None:
    p._ltp.update(prices or {}, **kw)


def set_fail(p: ScriptedProvider, flag: bool) -> None:
    p._fail = flag


def set_candles(p: ScriptedProvider, symbol: str, day: dt.date, bars: list[Bar]) -> None:
    p._candles[(symbol, day)] = list(bars)


class RecordingHub(Hub):
    """A Hub whose `inbox(user_id)` connects a subscription that records what it is sent."""

    def inbox(self, user_id: str, symbols: list[str] = ()) -> list[dict]:
        got: list[dict] = []

        async def send(message: dict) -> None:
            got.append(message)

        self.watch(self.connect(user_id, send), list(symbols))
        return got


class FailingDb:
    """Wraps a Database. Once armed, the next `transaction()` raises psycopg.OperationalError
    (one shot); once `read_armed`, the next `connection()` does. While `gate` is an unset asyncio.Event, `transaction()` sets `waiting` and
    blocks until the gate opens (to hold a save in the middle)."""

    def __init__(self, inner: Database):
        self._inner = inner
        self.armed = False
        self.read_armed = False
        self.gate: asyncio.Event | None = None
        self.waiting = asyncio.Event()

    @asynccontextmanager
    async def transaction(self):
        if self.gate is not None:
            self.waiting.set()
            await self.gate.wait()
        if self.armed:
            self.armed = False
            raise psycopg.OperationalError("simulated database failure")
        async with self._inner.transaction() as conn:
            yield conn

    @asynccontextmanager
    async def connection(self):
        if self.read_armed:
            self.read_armed = False
            raise psycopg.OperationalError("simulated database read failure")
        async with self._inner.connection() as conn:
            yield conn


def failing_db(db: Database) -> FailingDb:
    return FailingDb(db)


def arm_db_failure(svc) -> None:
    """Make the service's next database write fail."""
    svc._db.armed = True


def arm_db_read_failure(svc) -> None:
    """Make the service's next database read (connection()) fail."""
    svc._db.read_armed = True


async def one(conn, query: str, *args):
    """The first column of the first row (None when there is no row)."""
    cur = await conn.execute(query, args)
    row = await cur.fetchone()
    return None if row is None else row[0]


def limit_buy(cid: str, symbol: str, qty: int, price: float) -> dict:
    """An MIS LIMIT BUY request dict for ExchangeService.place."""
    return {"client_order_id": cid, "symbol": symbol, "side": "BUY", "product": "MIS",
            "type": "LIMIT", "qty": qty, "limit_price": price, "trigger_price": None}
