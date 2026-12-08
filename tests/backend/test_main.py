"""build_app: settings are required before anything connects; the production wiring; the
shutdown save. Never reads the owner's .env."""
import logging

import pytest
from fastapi.testclient import TestClient

from backend.auth.supabase_admin import SupabaseAdmin
from backend.main import build_app, save_on_shutdown
from backend.service import Refused
from backend.settings import Settings


def test_build_app_requires_settings(monkeypatch):
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    s = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x",
                 supabase_url="http://127.0.0.1:1")
    with pytest.raises(RuntimeError, match="SUPABASE_SECRET_KEY"):
        with TestClient(build_app(s)):
            pass


def test_failed_settings_check_still_closes_admin_client(monkeypatch):
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    closed = []

    async def aclose(self) -> None:
        closed.append(True)

    monkeypatch.setattr(SupabaseAdmin, "aclose", aclose)
    s = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x",
                 supabase_url="http://127.0.0.1:1")
    with pytest.raises(RuntimeError, match="SUPABASE_SECRET_KEY"):
        with TestClient(build_app(s)):
            pass
    assert closed == [True]


def test_build_app_wires_admin_and_quiets_pool_logs(monkeypatch):
    for name in ("psycopg.pool", "httpx2", "httpcore"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.NOTSET)
    s = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x",
                 supabase_url="http://127.0.0.1:1", supabase_secret_key="not-a-real-key")
    app = build_app(s)
    assert isinstance(app.state.admin, SupabaseAdmin)
    assert "not-a-real-key" not in repr(app.state.admin)
    assert logging.getLogger("psycopg.pool").level == logging.ERROR
    # httpx2/httpcore INFO lines carry full request URLs (Supabase admin calls, the JWKS URL).
    assert logging.getLogger("httpx2").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


class ShutdownService:
    def __init__(self, catching_up: bool, refuse: bool = False):
        self.catching_up = catching_up
        self.refuse = refuse
        self.saves = 0

    async def save_if_dirty(self) -> None:
        self.saves += 1
        if self.refuse:
            raise Refused(503, "Practice exchange is catching up")


async def test_shutdown_saves_when_live():
    service = ShutdownService(catching_up=False)
    await save_on_shutdown(service)
    assert service.saves == 1


async def test_shutdown_skips_save_while_catching_up():
    service = ShutdownService(catching_up=True)
    await save_on_shutdown(service)
    assert service.saves == 0


async def test_shutdown_refused_save_is_logged_not_raised(caplog):
    service = ShutdownService(catching_up=False, refuse=True)
    with caplog.at_level(logging.WARNING, logger="backend.main"):
        await save_on_shutdown(service)
    assert [r.getMessage() for r in caplog.records if r.name == "backend.main"] == [
        "shutdown save skipped: Refused"]
