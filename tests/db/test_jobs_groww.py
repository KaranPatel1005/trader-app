"""The feed kill switch (Decision 14) end to end: DailyJobs + FeedLoop(GrowwPrices) + DaySaver over a whole
day with the feed switched off make no Groww call of any kind; switching it on resumes them. The SDK, the
Keychain, the TOTP code, the storage and caffeinate are fakes; nothing reaches Groww or Supabase."""
import asyncio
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
from tests.backend.groww_fakes import FakeGrowwFeed, FakeNats, FakeSDK, FakeTime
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


class ClosableFeed(FakeGrowwFeed):
    """A fake GrowwFeed with the internals PricesOnlyFeed.close() tears down (registry entry, NATS loop)."""

    _nats_clients: dict = {}

    def __init__(self, api):
        super().__init__()
        self._client_key = ("jwt", id(self))
        self._nats_client = FakeNats()
        ClosableFeed._nats_clients[self._client_key] = self._nats_client


class Rig:
    """The FEED=groww pieces, wired the way build_app wires them, over the test DB with fake SDK edges."""

    def __init__(self, conn, monkeypatch, tmp_path, start):
        self.sdk = FakeSDK()
        self.feeds: list[ClosableFeed] = []
        self.logins: list[str] = []
        self.reads: list[str] = []
        monkeypatch.setattr(groww_client, "_sdk_files",
                            types.SimpleNamespace(__file__=str(tmp_path / "files.py")))
        ClosableFeed._nats_clients = {}

        def make_feed(api):
            feed = ClosableFeed(api)
            self.feeds.append(feed)
            return feed

        monkeypatch.setattr(groww_client, "GrowwFeed", make_feed)
        monkeypatch.setattr(make_feed, "_nats_clients", ClosableFeed._nats_clients, raising=False)

        def login(token, code):
            self.logins.append(code)
            return PricesOnlyClient(self.sdk)

        def read(account):
            self.reads.append(account)
            return SecretStr("not-a-secret")

        self.clock = ManualClock(start)
        sessions = SessionClock(load_holidays())
        self.service: ExchangeService | None = None
        enabled = self.enabled
        ft = FakeTime()
        self.limiter = RateLimiter(8, 250, now=ft.now, sleep=ft.sleep)
        self.session = GrowwSession(self.clock, sessions, enabled, read=read, login=login,
                                    totp=lambda s: "123456")
        provider = GrowwProvider(self.session, self.limiter, self.clock)
        self.live = LiveFeed(self.session, self.limiter, self.clock,
                             lambda: list(self.service.settings.universe))
        self.service = ExchangeService(ConnectionDatabase(conn), self.clock, provider, RecordingHub(),
                                       provider_name="groww", request_limit=250,
                                       login_status=self.session.status, live_status=self.live.status,
                                       request_counter=self.limiter.used_last_minute)
        self.storage, self.saver_db, self.awake = FakeStorage(), CountingDb(ConnectionDatabase(conn)), FakeAwake()
        saver = DaySaver(self.saver_db, provider, self.storage, self.clock, sessions, enabled)
        self.feed = FeedLoop(self.service, provider, self.clock, 1.0, source=GrowwPrices(self.live, provider))
        self.jobs = DailyJobs(self.clock, sessions, groww=self.session, saver=saver, awake=self.awake,
                              endpoint_writer=None, tunnel_reader=None, plain_logs=[], feed_enabled=enabled)

    def enabled(self) -> bool:
        return self.service.settings.feed_enabled

    async def switch(self, admin, on: bool) -> None:
        await self.service.reconfigure(dataclasses.replace(self.service.settings, feed_enabled=on), admin,
                                       "feed_enabled")

    async def step(self) -> None:
        await self.jobs.run_once()
        await self.feed.run_once()
        await self.settle()

    async def settle(self) -> None:
        """Let the live feed's background upkeep (start, rebuild) finish, as the next seconds would."""
        task = self.feed._source._upkeep
        if task is not None:
            await asyncio.wait({task}, timeout=5)

    def feed_calls(self) -> int:
        return sum(len(f.calls) for f in self.feeds)


async def test_kill_switch_stops_all_groww_use(conn, admin, monkeypatch, tmp_path):
    rig = Rig(conn, monkeypatch, tmp_path, ist("2026-12-08 06:00"))
    await rig.service.start()
    await rig.switch(admin, False)
    while rig.clock.now() <= ist("2026-12-08 18:00"):  # a whole trading day, feed off
        await rig.step()
        rig.clock.advance(60)
    assert rig.sdk.calls == [] and rig.feeds == [] and rig.logins == [] and rig.reads == []
    assert rig.storage.ensured == 0 and rig.storage.uploads == 0 and rig.saver_db.uses == 0
    assert rig.limiter.used_last_minute() == 0 and rig.session.status()["attempts_today"] == 0
    assert True in rig.awake.calls  # the other jobs kept running

    rig.clock.set(ist("2026-12-09 10:00"))
    await rig.switch(admin, True)
    await rig.step()
    assert rig.logins == ["123456"] and rig.reads == ["totp_token", "totp_secret"]
    assert len(rig.feeds) == 1
    names = {name for name, _ in rig.sdk.calls}
    assert {"get_instrument_by_exchange_and_trading_symbol", "get_ltp"} <= names
    assert rig.saver_db.uses > 0
    await rig.feed.close()


async def test_switch_off_mid_session_drops_feed_and_stops_sdk_use(conn, admin, monkeypatch, tmp_path):
    rig = Rig(conn, monkeypatch, tmp_path, ist("2026-12-08 10:00"))
    await rig.service.start()
    await rig.step()  # logs in, connects the live feed, polls
    assert rig.logins == ["123456"] and len(rig.feeds) == 1 and rig.live.connected
    feed = rig.feeds[0]
    assert [n for n, _ in feed.calls][:1] == ["subscribe_ltp"]
    rig.clock.advance(1)
    await rig.switch(admin, False)
    await rig.step()
    assert "unsubscribe_ltp" in [n for n, _ in feed.calls]
    assert feed._client_key not in ClosableFeed._nats_clients  # closed through PricesOnlyFeed.close()
    assert feed._nats_client._socket.closed == 1 and not feed._nats_client.consume_thread.is_alive()
    assert not rig.live.connected
    sdk_after, feed_after, minted = len(rig.sdk.calls), rig.feed_calls(), len(rig.logins)
    for _ in range(30):  # 30 minutes of steps, feed off
        rig.clock.advance(60)
        await rig.step()
    assert len(rig.sdk.calls) == sdk_after and rig.feed_calls() == feed_after
    assert len(rig.logins) == minted and len(rig.feeds) == 1


async def test_switch_off_while_catching_up_stops_started_feed(conn, admin, monkeypatch, tmp_path):
    rig = Rig(conn, monkeypatch, tmp_path, ist("2026-12-08 10:00"))
    await rig.service.start()
    await rig.live.start()  # as a startup attempt would have done
    assert len(rig.feeds) == 1 and rig.live.connected
    monkeypatch.setattr(rig.service, "_catching_up", True)

    async def no_retry() -> bool:
        return False

    monkeypatch.setattr(rig.service, "retry_catch_up", no_retry)
    await rig.feed.run_once()  # catching up, feed on: the feed is left alone, nothing polled
    sdk_before = len(rig.sdk.calls)
    await rig.switch(admin, False)
    await rig.step()
    feed = rig.feeds[0]
    assert "unsubscribe_ltp" in [n for n, _ in feed.calls] and not rig.live.connected
    assert feed._client_key not in ClosableFeed._nats_clients
    sdk_after, feed_after = len(rig.sdk.calls), rig.feed_calls()
    assert sdk_after == sdk_before
    for _ in range(10):
        rig.clock.advance(60)
        await rig.step()
    assert len(rig.sdk.calls) == sdk_after and rig.feed_calls() == feed_after and len(rig.feeds) == 1
