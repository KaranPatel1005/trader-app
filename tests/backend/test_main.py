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


# ---- Plan 3 Task 7: wiring, endpoint, main() ---------------------------------------------------

import asyncio  # noqa: E402

import httpx2  # noqa: E402

from backend import main as main_mod  # noqa: E402
from backend.jobs import DailyJobs  # noqa: E402
from backend.market import groww_client  # noqa: E402
from backend.market.groww import GrowwProvider  # noqa: E402
from backend.market.sources import GrowwPrices  # noqa: E402


def _base(**kw) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x",
                    supabase_url="http://127.0.0.1:1", supabase_secret_key="not-a-real-key", **kw)


def _no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("network or SDK touched at build time")

    async def refuse_async(*a, **k):
        raise AssertionError("network touched at build time")

    monkeypatch.setattr(httpx2.AsyncClient, "send", refuse_async)
    monkeypatch.setattr(groww_client, "GrowwAPI", refuse)
    monkeypatch.setattr(groww_client, "GrowwFeed", refuse)


def test_build_app_groww_wires_prices_only_provider(monkeypatch):
    _no_network(monkeypatch)
    app = build_app(_base(feed="groww"))
    service = app.state.service
    assert service.provider_name == "groww"
    assert isinstance(service._provider, GrowwProvider)
    assert isinstance(app.state.feed_loop._source, GrowwPrices)
    assert app.state.feed_loop._tick_seconds == 1.0
    limiter = service._request_counter.__self__
    assert (limiter._per_second, limiter._per_minute, service._request_limit) == (8, 250, 250)
    jobs = app.state.jobs
    assert isinstance(jobs, DailyJobs)
    assert jobs._groww is not None and jobs._saver is not None
    assert jobs._groww.status()["attempts_today"] == 0
    assert "not-a-real-key" not in repr(app.state.storage)


def test_build_app_fake_has_jobs_without_groww(monkeypatch):
    _no_network(monkeypatch)
    app = build_app(_base())
    assert app.state.service.provider_name == "fake"
    assert app.state.jobs._groww is None and app.state.jobs._saver is None
    assert app.state.storage is None
    assert app.state.jobs._tunnel_reader is not None  # no PUBLIC_URL, no DEV_CLOCK_START: watch the tunnel


def test_no_endpoint_with_dev_clock(monkeypatch):
    calls = []

    async def write(url):
        calls.append(("write", url))

    async def read(*a, **k):
        calls.append(("read",))
        return "https://abc.trycloudflare.com"

    monkeypatch.setattr(main_mod, "read_quicktunnel", read)
    s = _base(dev_clock_start="2026-12-08T10:00:00+05:30", public_url="https://x.example")
    app = build_app(s)
    assert app.state.jobs._tunnel_reader is None and app.state.jobs._endpoint_writer is None
    asyncio.run(main_mod.publish_endpoint(s, write))
    assert calls == []
    # PUBLIC_URL without a dev clock: written once at startup, and no watcher.
    s2 = _base(public_url="https://x.example")
    app2 = build_app(s2)
    asyncio.run(main_mod.publish_endpoint(s2, write))
    assert calls == [("write", "https://x.example")]
    assert app2.state.jobs._tunnel_reader is None


def test_main_runs_uvicorn_without_its_log_config(monkeypatch):
    seen = {}
    monkeypatch.setattr(main_mod, "setup_logging", lambda s: seen.setdefault("logging", s))
    monkeypatch.setattr(main_mod, "build_app", lambda s: seen.setdefault("app", ("app", s)))

    class Server:
        def __init__(self, config):
            seen["config"] = config

        def run(self, sockets=None):
            seen["sockets"] = sockets
            seen["listening"] = [s.getsockname() for s in sockets]

    monkeypatch.setattr(main_mod.uvicorn, "Server", Server)
    monkeypatch.setattr(main_mod, "PORT", 0)  # any free port: the real 8000 may be in use
    monkeypatch.setattr(main_mod, "Settings", lambda: _base())
    main_mod.main()
    config = seen["config"]
    assert config.app == seen["app"] and config.app[1] is seen["logging"]
    assert config.log_config is None
    assert seen["listening"][0][0] == "127.0.0.1"
    assert all(s.fileno() == -1 for s in seen["sockets"])  # closed once the server returns


def test_busy_port_exits_before_the_app_is_built_or_started(monkeypatch, caplog):
    """F3: the port is bound before the lifespan, so a busy port never reaches a Groww login or the DB."""
    import socket

    taken = socket.socket()
    taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as another backend would
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    try:
        seen = []
        monkeypatch.setattr(main_mod, "setup_logging", lambda s: None)
        monkeypatch.setattr(main_mod, "build_app", lambda s: seen.append("build_app"))
        monkeypatch.setattr(main_mod.uvicorn, "Server", lambda config: seen.append("server"))
        monkeypatch.setattr(main_mod, "PORT", taken.getsockname()[1])
        monkeypatch.setattr(main_mod, "Settings", lambda: _base())
        with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as e:
            main_mod.main()
        assert e.value.code not in (0, None)
        assert seen == []
        assert "in use" in caplog.text
    finally:
        taken.close()


# ---- Task 7 fix round 1: startup gating and bounded shutdown -----------------------------------

import time as _time  # noqa: E402
import types  # noqa: E402

from tests.helpers import ist  # noqa: E402


def _svc(catching_up: bool, open_: bool):
    return types.SimpleNamespace(catching_up=catching_up,
                                 session=types.SimpleNamespace(is_open=lambda now: open_))


def test_live_start_wanted_only_when_on_open_and_not_catching_up():
    now = ist("2026-12-08 10:00")
    assert main_mod.live_start_wanted(_svc(False, True), True, now) is True
    assert main_mod.live_start_wanted(_svc(True, True), True, now) is False   # catching up
    assert main_mod.live_start_wanted(_svc(False, True), False, now) is False  # feed off
    assert main_mod.live_start_wanted(_svc(False, False), True, now) is False  # market closed


class _Recorder:
    def __init__(self):
        self.seen: list[str] = []
        self.catching_up = False

    async def save_if_dirty(self):
        self.seen.append("save")

    async def close(self):
        self.seen.append("feed.close")

    def awake_close(self):
        self.seen.append("awake.close")


async def test_shutdown_cancels_others_but_waits_for_the_feed():
    r = _Recorder()
    stop = asyncio.Event()
    feed_task = asyncio.create_task(stop.wait())
    blocked = asyncio.create_task(asyncio.Event().wait())
    awake = types.SimpleNamespace(close=r.awake_close)
    t0 = _time.monotonic()
    ok = await main_mod.shutdown(stop, feed_task, [None, blocked], r, r, awake, wait=0.05, feed_wait=1.0)
    assert _time.monotonic() - t0 < 1.0
    assert ok is True and blocked.cancelled() and feed_task.done() and not feed_task.cancelled()
    assert r.seen == ["save", "feed.close", "awake.close"]


async def test_shutdown_skips_the_save_when_the_feed_step_does_not_finish(caplog):
    r = _Recorder()
    stop = asyncio.Event()
    gate = asyncio.Event()
    feed_task = asyncio.create_task(gate.wait())  # a feed step stuck in its save
    awake = types.SimpleNamespace(close=r.awake_close)
    ok = await main_mod.shutdown(stop, feed_task, [], r, r, awake, wait=0.05, feed_wait=0.05)
    assert ok is False and not feed_task.done() and not feed_task.cancelled()
    assert r.seen == ["feed.close", "awake.close"]
    assert "shutdown save skipped" in caplog.text
    gate.set()
    await feed_task


def test_shutdown_completes_when_a_jobs_step_blocks(monkeypatch):
    """Lifespan level: DailyJobs stuck in a step (a slow login) is cancelled after SHUTDOWN_WAIT, and the
    save, the feed close, keep-awake and the storage client close all still run."""
    seen: list[str] = []

    class FakeDb:
        def __init__(self, url):
            pass

        async def open(self):
            seen.append("db.open")

        async def close(self):
            seen.append("db.close")

    class FakeService:
        catching_up = False
        settings = types.SimpleNamespace(feed_enabled=True, universe=())
        session = types.SimpleNamespace(is_open=lambda now: False)
        provider_name = "groww"

        def __init__(self, *a, **k):
            pass

        async def start(self):
            seen.append("service.start")

        async def save_if_dirty(self):
            seen.append("save")

    class FakeFeedLoop:
        def __init__(self, *a, **k):
            pass

        async def run_forever(self, stop):
            await stop.wait()

        async def close(self):
            seen.append("feed.close")

    class StuckJobs:
        def __init__(self, *a, **k):
            pass

        async def run_forever(self, stop):
            seen.append("jobs.step")
            await asyncio.Event().wait()  # never returns, ignores stop

    class FakeAwake:
        def close(self):
            seen.append("awake.close")

    class FakeStorage:
        def __init__(self, *a, **k):
            pass

        async def ensure_bucket(self):
            seen.append("storage.ensure")

        async def aclose(self):
            seen.append("storage.aclose")

    _no_network(monkeypatch)
    for name, value in (("PoolDatabase", FakeDb), ("ExchangeService", FakeService), ("FeedLoop", FakeFeedLoop),
                        ("DailyJobs", StuckJobs), ("KeepAwake", FakeAwake), ("StorageClient", FakeStorage),
                        ("SHUTDOWN_WAIT", 0.1)):
        monkeypatch.setattr(main_mod, name, value)
    app = build_app(_base(feed="groww", public_url="https://x.example"))

    async def no_endpoint(settings, write):
        return None

    monkeypatch.setattr(main_mod, "publish_endpoint", no_endpoint)
    with TestClient(app):
        t0 = _time.monotonic()
    assert _time.monotonic() - t0 < 3  # not held by the stuck step
    assert "jobs.step" in seen
    assert seen[-5:] == ["save", "feed.close", "awake.close", "db.close", "storage.aclose"]
