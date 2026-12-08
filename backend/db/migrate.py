"""Apply supabase/migrations/*.sql in name order, once each, recording a checksum per file.

CLI: `uv run python -m backend.db.migrate` applies them to DATABASE_URL (autocommit, so each file
commits on its own) and prints the versions it applied.
"""
import asyncio
import hashlib
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
LOCK_KEY = 81_726_354

_BOOTSTRAP = """
create schema if not exists private;
revoke all on schema private from public, anon, authenticated;
create table if not exists private.schema_migrations (
  version text primary key,
  sha256 text not null,
  applied_at timestamptz not null default now()
);
"""


async def apply_migrations(conn: psycopg.AsyncConnection,
                           directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Refuse to run if any applied file is missing or changed. Otherwise run each
    not-yet-applied file inside `conn.transaction()` (a savepoint when the caller already has a
    transaction open) and return the versions applied. Holds a session-level
    advisory lock for the whole run, so two runners never interleave."""
    await conn.execute("select pg_advisory_lock(%s)", [LOCK_KEY])
    try:
        async with conn.transaction():
            await conn.execute(_BOOTSTRAP)
        cur = await conn.execute("select version, sha256 from private.schema_migrations")
        applied = dict(await cur.fetchall())
        files = sorted(Path(directory).glob("*.sql"), key=lambda p: p.name)
        bodies = {p.stem: p.read_bytes() for p in files}
        digests = {v: hashlib.sha256(b).hexdigest() for v, b in bodies.items()}
        # Check every applied version before applying anything new.
        for version, recorded in sorted(applied.items()):
            if version not in digests:
                raise RuntimeError(f"Migration {version} was applied but its file is missing")
            if digests[version] != recorded:
                raise RuntimeError(f"Migration {version} was changed after it was applied")
        done: list[str] = []
        for version, body in bodies.items():
            if version in applied:
                continue
            async with conn.transaction():
                await conn.execute(body.decode("utf-8"))
                await conn.execute(
                    "insert into private.schema_migrations (version, sha256) values (%s, %s)",
                    [version, digests[version]])
            done.append(version)
        return done
    finally:
        # A failed transaction cannot run the unlock; the original error is the one to raise,
        # and the lock then ends with the session (or the caller's own unlock after rollback).
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
            await conn.execute("select pg_advisory_unlock(%s)", [LOCK_KEY])


async def _main() -> None:
    from backend.settings import Settings

    settings = Settings()
    settings.require("database_url")
    try:
        conn = await psycopg.AsyncConnection.connect(
            settings.database_url.get_secret_value(), autocommit=True)
    except Exception as e:
        raise RuntimeError(f"Could not connect to DATABASE_URL: {type(e).__name__}") from None
    async with conn:
        for version in await apply_migrations(conn):
            print(version)


if __name__ == "__main__":
    asyncio.run(_main())
