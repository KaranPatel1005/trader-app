"""Database fixtures for tests/db.

Reads only TEST_DATABASE_URL and DATABASE_URL (environment first, else just those two lines of
.env); never builds Settings from .env and never prints either URL. Everything a test does is
rolled back: `db_conn` holds one outer transaction for the whole session (migrations applied
inside it), and `conn` wraps each test in a savepoint. Shared helpers live in helpers.py; the
ExchangeService fixtures (clock, hub, provider, svc, learner, admin) are at the end.
"""
import os
from pathlib import Path

import psycopg
import pytest
import pytest_asyncio
from psycopg import sql

from backend.clock import ManualClock
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.db.migrate import apply_migrations
from backend.service import ExchangeService
from tests.db.helpers import RecordingHub, ScriptedProvider, failing_db, make_user
from tests.helpers import ist

REPO_ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SHIM_SQL = HERE / "supabase_shim.sql"
_KEYS = ("TEST_DATABASE_URL", "DATABASE_URL")


def _read_urls() -> dict[str, str | None]:
    """TEST_DATABASE_URL and DATABASE_URL from the environment, else from .env lines."""
    found: dict[str, str | None] = {k: os.environ.get(k) or None for k in _KEYS}
    env_file = REPO_ROOT / ".env"
    if any(v is None for v in found.values()) and env_file.exists():
        for line in env_file.read_text().splitlines():
            key, sep, value = line.strip().partition("=")
            key = key.removeprefix("export ").strip()
            if sep and key in _KEYS and found[key] is None:
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                found[key] = value or None
    return found


def pytest_collection_modifyitems(config, items):
    for item in items:
        if HERE in Path(item.path).resolve().parents:
            item.add_marker(pytest.mark.db)


@pytest_asyncio.fixture(scope="session")
async def db_conn():
    urls = _read_urls()
    test_url = urls["TEST_DATABASE_URL"]
    if test_url is None:
        pytest.fail("TEST_DATABASE_URL not set", pytrace=False)
    if test_url == urls["DATABASE_URL"]:
        pytest.fail("TEST_DATABASE_URL equals DATABASE_URL; refusing to run", pytrace=False)
    try:
        aconn = await psycopg.AsyncConnection.connect(test_url, autocommit=True)
    except Exception as e:
        raise RuntimeError(f"Could not connect to TEST_DATABASE_URL: {type(e).__name__}") from None
    del test_url, urls
    try:
        await aconn.execute("set lock_timeout = '5s'")
        async with aconn.transaction(force_rollback=True):
            has_auth = await (await aconn.execute(
                "select exists (select 1 from pg_namespace where nspname = 'auth')")).fetchone()
            if not has_auth[0]:
                await aconn.execute(SHIM_SQL.read_text())
            await apply_migrations(aconn)
            for table in ("exchange_state", "profiles", "settings"):
                cur = await aconn.execute(
                    sql.SQL("select exists (select 1 from {})").format(sql.Identifier(table)))
                if (await cur.fetchone())[0]:
                    pytest.fail("TEST_DATABASE_URL points at a database in use", pytrace=False)
            yield aconn
    finally:
        await aconn.close()


@pytest_asyncio.fixture
async def conn(db_conn):
    async with db_conn.transaction(force_rollback=True):
        yield db_conn


# --- ExchangeService fixtures (Tasks 9-13) ------------------------------------------------------

START_PRICES = {"TCS": 3900.0, "INFY": 1500.0, "HAL": 4000.0}


@pytest.fixture
def clock():
    return ManualClock(ist("2026-12-08 10:00"))


@pytest.fixture
def hub():
    return RecordingHub()


@pytest.fixture
def provider():
    return ScriptedProvider(ltp=START_PRICES)


@pytest.fixture
def holidays() -> dict[str, str] | None:
    """The svc fixture's trading calendar: None reads the shipped holidays file. A test module
    that asserts on which years are loaded overrides this with a fixed dict."""
    return None


@pytest_asyncio.fixture
async def svc(conn, clock, provider, hub, holidays):
    """A started service on an empty database, which has ticked TCS, INFY and HAL at the clock
    time. Its database is failing_db(...): arm_db_failure(svc) makes the next write fail."""
    service = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub,
                              holidays=holidays)
    await service.start()
    for symbol, ltp in START_PRICES.items():
        await service.on_tick(symbol, ltp, clock.now())
    return service


@pytest_asyncio.fixture
async def learner(conn, svc, clock):
    """A learner with the disclaimer accepted and a ₹1,00,000 wallet."""
    uid = await make_user(conn, "learner@x.test")
    await store.set_disclaimer(conn, uid, clock.now())
    await svc.open_wallet(uid, 100000)
    return uid


@pytest_asyncio.fixture
async def admin(conn):
    return await make_user(conn, "admin@x.test", role="super_admin", name="Admin")
