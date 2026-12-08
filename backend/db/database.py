"""Database access: a pool in production, one connection in tests.

`transaction()` yields a connection inside a transaction block (committed on success, rolled back
on error). `connection()` yields an autocommit connection for reads, with no transaction block.
"""
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool


class Database(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[AsyncConnection]: ...

    def connection(self) -> AbstractAsyncContextManager[AsyncConnection]: ...


class PoolDatabase:
    def __init__(self, url: str):
        # prepare_threshold=None: no server-side prepared statements, which a transaction-mode
        # pooler (Supabase's port 6543) cannot share between clients.
        self._pool = AsyncConnectionPool(
            url, min_size=1, max_size=4, open=False,
            kwargs={"autocommit": True, "prepare_threshold": None})

    async def open(self, timeout: float = 10.0) -> None:
        try:
            await self._pool.open(wait=True, timeout=timeout)
        except Exception as e:
            await self._pool.close()
            raise RuntimeError(f"Could not connect to DATABASE_URL: {type(e).__name__}") from None

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self._pool.connection() as conn, conn.transaction():
            yield conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        async with self._pool.connection() as conn:
            yield conn


class ConnectionDatabase:
    """The test version over one connection: `transaction()` is a savepoint on it."""

    def __init__(self, conn: AsyncConnection):
        self._conn = conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self._conn.transaction():
            yield self._conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        yield self._conn
