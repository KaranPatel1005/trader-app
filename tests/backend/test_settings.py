import pytest
from pydantic import ValidationError

from backend.settings import Settings, default_universe


def test_reads_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pw@h:5432/db")
    s = Settings(_env_file=None)
    assert s.database_url.get_secret_value().endswith("/db")
    assert "pw" not in repr(s) and "pw" not in str(s.model_dump())


def test_require_names_missing_env_vars(monkeypatch):
    for k in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL, SUPABASE_URL"):
        Settings(_env_file=None).require("database_url", "supabase_url")


def test_naive_dev_clock_rejected(monkeypatch):
    monkeypatch.setenv("DEV_CLOCK_START", "2026-12-08T10:00:00")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_default_universe():
    u = default_universe()
    assert len(u) == 100 == len(set(u)) and {"M&M", "BAJAJ-AUTO", "TCS"} <= set(u)
    assert all(s and "|" not in s and s == s.upper() for s in u)


def test_require_treats_empty_and_blank_as_missing(monkeypatch):
    for k in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=None, database_url="", supabase_url="  ",
                 supabase_secret_key=" \t")
    with pytest.raises(RuntimeError, match="DATABASE_URL, SUPABASE_URL, SUPABASE_SECRET_KEY"):
        s.require("database_url", "supabase_url", "supabase_secret_key")
    Settings(_env_file=None, database_url="postgresql://x@h/db").require("database_url")


def test_groww_feed_refuses_dev_clock():
    with pytest.raises(ValidationError, match="DEV_CLOCK_START"):
        Settings(_env_file=None, feed="groww", dev_clock_start="2026-12-08T10:00:00+05:30")


def test_groww_feed_defaults():
    s = Settings(_env_file=None)
    assert s.feed == "fake" and s.groww_tick_seconds == 1.0
    assert s.tunnel_metrics_url == "http://127.0.0.1:20241"
    assert str(s.log_dir).endswith("Library/Logs/TraderApp")
    assert Settings(_env_file=None, feed="groww").feed == "groww"


def test_log_dir_expands_home_and_must_be_absolute(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOG_DIR", "~/x")
    assert Settings(_env_file=None).log_dir == tmp_path / "x"
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "abs"))
    assert Settings(_env_file=None).log_dir == tmp_path / "abs"
    for bad in ("", "relative/logs", "."):
        monkeypatch.setenv("LOG_DIR", bad)
        with pytest.raises(ValidationError, match="LOG_DIR"):
            Settings(_env_file=None)
    monkeypatch.delenv("LOG_DIR")
    assert Settings(_env_file=None).log_dir.is_absolute()
