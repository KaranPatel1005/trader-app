"""PoolDatabase: a failed connect names only the error type, never the URL."""
import pytest

from backend.db.database import PoolDatabase


async def test_open_failure_hides_url():
    db = PoolDatabase("postgresql://nobody:hunter2@127.0.0.1:1/none?connect_timeout=1")
    with pytest.raises(RuntimeError) as info:
        await db.open(timeout=1.0)
    assert str(info.value).startswith("Could not connect to DATABASE_URL: ")
    assert "hunter2" not in str(info.value) and info.value.__cause__ is None
    assert info.value.__suppress_context__
