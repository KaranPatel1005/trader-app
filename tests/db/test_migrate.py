import shutil
from pathlib import Path

import psycopg
import pytest

from backend.db.migrate import MIGRATIONS_DIR, apply_migrations


def copy_migrations(dest: Path) -> Path:
    """A copy of the real migrations (all already applied by db_conn) to add files to."""
    shutil.copytree(MIGRATIONS_DIR, dest, dirs_exist_ok=True)
    return dest


async def test_apply_is_idempotent(conn):
    assert await apply_migrations(conn) == []  # db_conn already applied all


async def test_changed_migration_refused(conn, tmp_path):
    first = sorted(copy_migrations(tmp_path).glob("*.sql"))[0]
    first.write_text(first.read_text() + "\n-- edited\n")
    message = f"Migration {first.stem} was changed after it was applied"
    with pytest.raises(RuntimeError, match=message):
        await apply_migrations(conn, tmp_path)


async def test_changed_migration_blocks_every_new_one(conn, tmp_path):
    """Checksums are all checked first: a new file that sorts before the edited one (or after
    it) is not applied."""
    files = sorted(copy_migrations(tmp_path).glob("*.sql"))
    last = files[-1]
    last.write_text(last.read_text() + "\n-- edited\n")
    between = f"{int(files[0].stem.split('_')[0]) + 1}_between"
    assert files[0].stem < between < last.stem
    (tmp_path / f"{between}.sql").write_text("create table zz_between (x int);")
    (tmp_path / "20990101000000_later.sql").write_text("create table zz_later (x int);")
    with pytest.raises(RuntimeError, match=f"Migration {last.stem} was changed"):
        await apply_migrations(conn, tmp_path)
    cur = await conn.execute(
        "select to_regclass('zz_between') is null, to_regclass('zz_later') is null,"
        " (select count(*) from private.schema_migrations)")
    assert await cur.fetchone() == (True, True, len(files))


async def test_missing_applied_migration_refused(conn, tmp_path):
    files = sorted(copy_migrations(tmp_path).glob("*.sql"))
    files[0].unlink()
    (tmp_path / "20990101000000_later.sql").write_text("create table zz_later (x int);")
    message = f"Migration {files[0].stem} was applied but its file is missing"
    with pytest.raises(RuntimeError, match=message):
        await apply_migrations(conn, tmp_path)
    cur = await conn.execute("select to_regclass('zz_later') is null")
    assert await cur.fetchone() == (True,)


async def test_new_migrations_run_in_name_order_and_are_recorded(conn, tmp_path):
    copy_migrations(tmp_path)
    (tmp_path / "20990101000001_second.sql").write_text(
        "insert into zz_migrate_probe values ('second');")
    (tmp_path / "20990101000000_first.sql").write_text(
        "create table zz_migrate_probe (step text);")
    assert await apply_migrations(conn, tmp_path) == ["20990101000000_first",
                                                     "20990101000001_second"]
    rows = await (await conn.execute("select step from zz_migrate_probe")).fetchall()
    assert rows == [("second",)]
    recorded = await (await conn.execute(
        "select version, length(sha256) from private.schema_migrations"
        " where version like '2099%' order by version")).fetchall()
    assert recorded == [("20990101000000_first", 64), ("20990101000001_second", 64)]
    assert await apply_migrations(conn, tmp_path) == []


async def test_failed_migration_is_not_recorded(conn, tmp_path):
    copy_migrations(tmp_path)
    (tmp_path / "20990101000000_bad.sql").write_text(
        "create table zz_half_done (x int); select 1/0;")
    with pytest.raises(psycopg.errors.DivisionByZero):
        await apply_migrations(conn, tmp_path)
    cur = await conn.execute(
        "select to_regclass('zz_half_done') is null,"
        " not exists (select 1 from private.schema_migrations where version like '2099%')")
    assert await cur.fetchone() == (True, True)


async def test_advisory_lock_released_after_run(conn, tmp_path):
    await apply_migrations(conn, copy_migrations(tmp_path))
    cur = await conn.execute(
        "select count(*) from pg_locks where locktype = 'advisory' and pid = pg_backend_pid()")
    assert (await cur.fetchone())[0] == 0
