"""Database fixtures for tests/db.

Reads only TEST_DATABASE_URL and DATABASE_URL (environment first, else just those two lines of
.env); never builds Settings from .env and never prints either URL. Everything a test does is
rolled back: `db_conn` holds one outer transaction for the whole session (migrations applied
inside it), and `conn` wraps each test in a savepoint.
"""
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest
import pytest_asyncio
from psycopg import sql

from backend.db.migrate import apply_migrations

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
