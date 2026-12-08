"""The feed kill switch (Decision 14) end to end: DailyJobs + FeedLoop(GrowwPrices) + DaySaver over a whole
day with the feed switched off make no Groww call of any kind; switching it on resumes them. The SDK, the
Keychain, the TOTP code, the storage and caffeinate are fakes; nothing reaches Groww or Supabase."""
import dataclasses
import types
from contextlib import asynccontextmanager

from pydantic import SecretStr

from backend.clock import ManualClock
from backend.daysaver import DaySaver
from backend.db.database import ConnectionDatabase
from backend.feed import FeedLoop
from backend.jobs import DailyJobs
from backend.market import groww_client
from backend.market.groww import GrowwProvider
from backend.market.groww_client import PricesOnlyClient
from backend.market.groww_feed import LiveFeed
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.sources import GrowwPrices
from backend.service import ExchangeService
from engine.calendar import SessionClock, load_holidays
from tests.backend.groww_fakes import FakeGrowwFeed, FakeSDK, FakeTime
from tests.db.helpers import RecordingHub
from tests.helpers import ist


class CountingDb:
    def __init__(self, db):
        self._db = db
        self.uses = 0

    @asynccontextmanager
    async def connection(self):
        self.uses += 1
        async with self._db.connection() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self):
        self.uses += 1
        async with self._db.transaction() as conn:
            yield conn


class FakeStorage:
    def __init__(self):
        self.ensured = 0
        self.uploads = 0

    async def ensure_bucket(self):
        self.ensured += 1

    async def upload(self, path, data):
        self.uploads += 1


class FakeAwake:
    def __init__(self):
        self.calls: list[bool] = []

    def set(self, wanted: bool) -> None:
        self.calls.append(wanted)


async def test_kill_switch_stops_all_groww_use(conn, admin, monkeypatch, tmp_path):
    sdk = FakeSDK()
    built, logins, reads = [], [], []
    monkeypatch.setattr(groww_client, "_sdk_files", types.SimpleNamespace(__file__=str(tmp_path / "files.py")))
    monkeypatch.setattr(groww_client, "GrowwFeed", lambda api: built.append(api) or FakeGrowwFeed())

    def login(token, code):
        logins.append(code)
        return PricesOnlyClient(sdk)

    def read(account):
        reads.append(account)
        return SecretStr("not-a-secret")

    clock = ManualClock(ist("2026-12-08 06:00"))
    sessions = SessionClock(load_holidays())
    service: ExchangeService | None = None

    def enabled() -> bool:
        return service.settings.feed_enabled

    ft = FakeTime()
    limiter = RateLimiter(8, 250, now=ft.now, sleep=ft.sleep)
    session = GrowwSession(clock, sessions, enabled, read=read, login=login, totp=lambda s: "123456")
    provider = GrowwProvider(session, limiter, clock)
    live = LiveFeed(session, limiter, clock, lambda: list(service.settings.universe))
    prices = GrowwPrices(live, provider)
    service = ExchangeService(ConnectionDatabase(conn), clock, provider, RecordingHub(),
                              provider_name="groww", request_limit=250, login_status=session.status,
                              live_status=live.status, request_counter=limiter.used_last_minute)
    await service.start()
    await service.reconfigure(dataclasses.replace(service.settings, feed_enabled=False), admin, "feed_enabled")
    storage, saver_db, awake = FakeStorage(), CountingDb(ConnectionDatabase(conn)), FakeAwake()
    saver = DaySaver(saver_db, provider, storage, clock, sessions, enabled)
    feed = FeedLoop(service, provider, clock, 1.0, source=prices)
    jobs = DailyJobs(clock, sessions, groww=session, saver=saver, awake=awake, endpoint_writer=None,
                     tunnel_reader=None, plain_logs=[], feed_enabled=enabled)

    async def step():
        await jobs.run_once()
        await feed.run_once()

    while clock.now() <= ist("2026-12-08 18:00"):  # a whole trading day, feed off
        await step()
        clock.advance(60)
    assert sdk.calls == [] and built == [] and logins == [] and reads == []
    assert storage.ensured == 0 and storage.uploads == 0 and saver_db.uses == 0
    assert limiter.used_last_minute() == 0 and session.status()["attempts_today"] == 0
    assert True in awake.calls  # the other jobs kept running

    clock.set(ist("2026-12-09 10:00"))
    await service.reconfigure(dataclasses.replace(service.settings, feed_enabled=True), admin, "feed_enabled")
    await step()
    assert logins == ["123456"] and reads == ["totp_token", "totp_secret"]
    assert len(built) == 1
    names = {name for name, _ in sdk.calls}
    assert {"get_instrument_by_exchange_and_trading_symbol", "get_ltp"} <= names
    assert saver_db.uses > 0
    await feed.close()
