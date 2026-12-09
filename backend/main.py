"""The production server: build_app wires the real pieces; `python -m backend.main` serves it on
127.0.0.1:8000. The port is bound first, so a busy port exits before anything starts.

FEED=fake runs the fake provider. FEED=groww wires the Groww session (TOTP login from the Keychain, on
login only), the shared 8/s 250/min limiter, the prices-only provider, the live feed with batch-LTP
fallback, the Storage client and the day saver. Both run DailyJobs (login schedule, day saver,
keep-awake, tunnel address, plain-log rotation). Building the app touches no network and no Keychain.

Startup checks the settings before anything connects, opens the pool, ensures the stock-days bucket
(groww; a failure is only logged), starts the exchange (catching up if it was down), records the
endpoint (PUBLIC_URL once, else the tunnel watcher in DailyJobs; neither with DEV_CLOCK_START), tries
to start the live feed in the background (groww, feed on, market open) and starts the feed and jobs
loops. Shutdown stops both loops, saves a changed snapshot (not while catching up), stops the live
feed, stops keep-awake and closes the pool and the HTTP clients.
"""
import asyncio
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
import uvicorn
from fastapi import FastAPI
from pydantic import SecretStr

from backend.api.app import AppDeps, create_app
from backend.auth.supabase_admin import SupabaseAdmin
from backend.auth.tokens import TokenVerifier
from backend.clock import make_clock
from backend.db import store
from backend.db.database import PoolDatabase
from backend.db.store import PgProfiles
from backend.events import Hub
from backend.daysaver import DaySaver
from backend.feed import FeedLoop
from backend.jobs import DailyJobs
from backend.logs import setup_logging
from backend.market.fake import FakeProvider
from backend.market.groww import GrowwProvider
from backend.market.groww_feed import LiveFeed
from backend.market.groww_session import GrowwSession
from backend.market.limiter import RateLimiter
from backend.market.sources import GrowwPrices
from backend.ops.keepawake import KeepAwake
from backend.ops.tunnel import read_quicktunnel
from backend.service import ExchangeService, Refused
from backend.settings import Settings
from backend.storage import StorageClient
from engine.calendar import SessionClock, load_holidays

log = logging.getLogger(__name__)

HOST, PORT = "127.0.0.1", 8000
GROWW_PER_SECOND, GROWW_PER_MINUTE = 8, 250
PLAIN_LOGS = ("launchd-backend.log", "tunnel.log")
SHUTDOWN_WAIT = 2.0  # seconds the starter and DailyJobs get to finish their step before they are cancelled
FEED_SHUTDOWN_WAIT = 10.0  # seconds the feed loop gets to finish its step; it is never cancelled


async def save_on_shutdown(service) -> None:
    """Save a changed snapshot, unless catching up (the saved one is still the gap start)."""
    if service.catching_up:
        return
    try:
        await service.save_if_dirty()
    except Refused as e:
        log.warning("shutdown save skipped: %s", type(e).__name__)


async def publish_endpoint(settings: Settings, write) -> None:
    """PUBLIC_URL is written once at startup; never with DEV_CLOCK_START (Decision 13)."""
    if settings.dev_clock_start is None and settings.public_url:
        await write(settings.public_url)


def watch_tunnel(settings: Settings) -> bool:
    """The quick-tunnel watcher runs only without PUBLIC_URL and without DEV_CLOCK_START."""
    return settings.dev_clock_start is None and not settings.public_url


def live_start_wanted(service, feed_enabled: bool, now) -> bool:
    """The startup live-feed attempt: feed on, market open, and not catching up (the first maintain after
    the catch-up starts it then)."""
    return feed_enabled and not service.catching_up and service.session.is_open(now)


async def shutdown(stop: asyncio.Event, feed_task, others, service, feed, awake,
                   wait: float | None = None, feed_wait: float | None = None) -> bool:
    """Stop the loops, then save and close. Returns whether the shutdown save ran.

    The other tasks (the live-feed starter, DailyJobs: login, day saver, keep-awake, tunnel, log
    rotation) touch no engine state; they get `wait` seconds to finish their step and are then
    cancelled. The feed loop is never cancelled: a step can be in the middle of an engine change and
    its save. It stops at a step boundary once `stop` is set, and gets `feed_wait` seconds. If it is
    still running then, the shutdown save is skipped, so the last committed snapshot and rows stay
    consistent. The live feed, keep-awake and (in the caller) the clients are closed either way.
    Task 8's launchd plist sets ExitTimeOut above SHUTDOWN_WAIT and FEED_SHUTDOWN_WAIT to cover these waits.
    """
    wait = SHUTDOWN_WAIT if wait is None else wait
    feed_wait = FEED_SHUTDOWN_WAIT if feed_wait is None else feed_wait
    loop = asyncio.get_running_loop()
    feed_deadline = loop.time() + feed_wait
    stop.set()
    others = [t for t in others if t is not None]
    if others:
        _, pending = await asyncio.wait(others, timeout=wait)
        for task in pending:
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)
    feed_done = True
    if feed_task is not None:
        done, _ = await asyncio.wait({feed_task}, timeout=max(0.0, feed_deadline - loop.time()))
        feed_done = bool(done)
        if feed_done:
            await asyncio.gather(feed_task, return_exceptions=True)
        else:
            log.warning("shutdown: feed loop still in a step; shutdown save skipped")
    try:
        if feed_done:
            await save_on_shutdown(service)
    finally:
        try:
            await feed.close()  # stops the live feed
        except Exception as e:
            log.warning("shutdown: closing the feed failed: %s", type(e).__name__)
        awake.close()
    return feed_done


async def _start_live(live: LiveFeed) -> None:
    try:
        await live.start()
    except Exception as e:  # the batch-LTP fallback and maintain() cover it
        log.warning("live feed: first start failed: %s", type(e).__name__)


def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    # A failed pool connect would otherwise log the host, port and user.
    logging.getLogger("psycopg.pool").setLevel(logging.ERROR)
    # Their INFO lines carry full request URLs (Supabase admin calls, the JWKS fetch).
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # Nothing below connects or reads the Keychain; the lifespan checks the settings first.
    url = settings.database_url.get_secret_value() if settings.database_url else ""
    supabase_url = settings.supabase_url or ""
    secret_key = settings.supabase_secret_key or SecretStr("")
    db = PoolDatabase(url)
    clock = make_clock(settings)
    sessions = SessionClock(load_holidays())  # trading days for the login, saver and keep-awake
    hub = Hub()
    service: ExchangeService | None = None

    def feed_enabled() -> bool:
        return service is not None and service.settings is not None and service.settings.feed_enabled

    session = live = storage = saver = None
    if settings.feed == "groww":
        session = GrowwSession(clock, sessions, feed_enabled)
        limiter = RateLimiter(GROWW_PER_SECOND, GROWW_PER_MINUTE)
        provider = GrowwProvider(session, limiter, clock)
        live = LiveFeed(session, limiter, clock, lambda: list(service.settings.universe))
        source = GrowwPrices(live, provider)
        storage = StorageClient(supabase_url, secret_key)
        service = ExchangeService(db, clock, provider, hub, provider_name="groww",
                                  request_limit=GROWW_PER_MINUTE, login_status=session.status,
                                  live_status=live.status, request_counter=limiter.used_last_minute,
                                  storage=storage)
        feed = FeedLoop(service, provider, clock, settings.groww_tick_seconds, source=source)
        saver = DaySaver(db, provider, storage, clock, sessions, feed_enabled)
    else:
        provider = FakeProvider(clock)
        service = ExchangeService(db, clock, provider, hub)
        feed = FeedLoop(service, provider, clock, settings.fake_tick_seconds)

    async def write_endpoint(endpoint: str) -> None:
        async with db.transaction() as conn:
            await store.set_endpoint(conn, endpoint, clock.now())

    tunnel_client = httpx2.AsyncClient() if watch_tunnel(settings) else None
    tunnel_reader = None
    if tunnel_client is not None:
        async def tunnel_reader() -> str | None:
            return await read_quicktunnel(tunnel_client, settings.tunnel_metrics_url)

    awake = KeepAwake()
    jobs = DailyJobs(clock, sessions, groww=session, saver=saver, awake=awake,
                     endpoint_writer=write_endpoint if tunnel_reader is not None else None,
                     tunnel_reader=tunnel_reader,
                     plain_logs=[settings.log_dir / name for name in PLAIN_LOGS],
                     feed_enabled=feed_enabled)
    admin = SupabaseAdmin(supabase_url, secret_key)
    app = create_app(AppDeps(settings=settings, service=service,
                             verifier=TokenVerifier(supabase_url), profiles=PgProfiles(db),
                             db=db, hub=hub, admin=admin))
    app.state.feed_loop = feed
    app.state.jobs = jobs
    app.state.storage = storage

    async def close_clients() -> None:
        for client in (admin, storage, tunnel_client):
            if client is None:
                continue
            try:
                await client.aclose()
            except Exception as e:
                log.warning("shutdown: closing a client failed: %s", type(e).__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            settings.require("database_url", "supabase_url", "supabase_secret_key")
            await db.open()
            try:
                if storage is not None:
                    try:
                        await storage.ensure_bucket()
                    except Exception as e:  # the day saver ensures it again before its first upload
                        log.warning("startup: ensure bucket failed: %s", type(e).__name__)
                await service.start()
                await publish_endpoint(settings, write_endpoint)
                starter = None
                if live is not None and live_start_wanted(service, feed_enabled(), clock.now()):
                    starter = asyncio.create_task(_start_live(live))
                stop = asyncio.Event()
                feed_task = asyncio.create_task(feed.run_forever(stop))
                jobs_task = asyncio.create_task(jobs.run_forever(stop))
                try:
                    yield
                finally:
                    if starter is not None:
                        starter.cancel()
                    await shutdown(stop, feed_task, [starter, jobs_task], service, feed, awake)
            finally:
                await db.close()
        finally:
            await close_clients()

    app.router.lifespan_context = lifespan
    return app


def bind_port(host: str, port: int) -> socket.socket:
    """Binds and listens on host:port, or exits. main() calls it before the app is even built: uvicorn
    binds only after the lifespan has started (DB, catch-up, DailyJobs' Groww login), so a busy port
    under launchd's KeepAlive would otherwise be a restart loop that logs in on every restart."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn: TIME_WAIT never blocks a restart
    try:
        sock.bind((host, port))
        sock.listen(2048)
    except OSError as e:
        sock.close()
        log.error("%s:%d is in use (%s); is another backend running? Not starting.",
                  host, port, type(e).__name__)
        raise SystemExit(1) from None
    return sock


def main() -> None:
    settings = Settings()
    setup_logging(settings)
    sock = bind_port(HOST, PORT)
    try:
        config = uvicorn.Config(build_app(settings), log_config=None)
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        sock.close()


if __name__ == "__main__":
    main()
