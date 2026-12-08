"""The production server: build_app wires the real pieces; `python -m backend.main` serves it on
127.0.0.1:8000.

Startup checks the settings before anything connects, opens the pool, starts the exchange
(catching up if it was down), records the public URL if set and starts the feed loop. Shutdown
stops the loop, saves a changed snapshot (not while catching up) and closes the pool.
"""
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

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
from backend.feed import FeedLoop
from backend.market.fake import FakeProvider
from backend.service import ExchangeService, Refused
from backend.settings import Settings

log = logging.getLogger(__name__)

HOST, PORT = "127.0.0.1", 8000


async def save_on_shutdown(service) -> None:
    """Save a changed snapshot, unless catching up (the saved one is still the gap start)."""
    if service.catching_up:
        return
    try:
        await service.save_if_dirty()
    except Refused as e:
        log.warning("shutdown save skipped: %s", type(e).__name__)


def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    # A failed pool connect would otherwise log the host, port and user.
    logging.getLogger("psycopg.pool").setLevel(logging.ERROR)
    # Their INFO lines carry full request URLs (Supabase admin calls, the JWKS fetch).
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # Nothing below connects; the lifespan checks the settings first.
    url = settings.database_url.get_secret_value() if settings.database_url else ""
    supabase_url = settings.supabase_url or ""
    db = PoolDatabase(url)
    clock = make_clock(settings)
    provider = FakeProvider(clock)
    hub = Hub()
    service = ExchangeService(db, clock, provider, hub)
    admin = SupabaseAdmin(supabase_url, settings.supabase_secret_key or SecretStr(""))
    app = create_app(AppDeps(settings=settings, service=service,
                             verifier=TokenVerifier(supabase_url), profiles=PgProfiles(db),
                             db=db, hub=hub, admin=admin))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            settings.require("database_url", "supabase_url", "supabase_secret_key")
            await db.open()
            try:
                await service.start()
                if settings.public_url:
                    async with db.transaction() as conn:
                        await store.set_endpoint(conn, settings.public_url, clock.now())
                stop = asyncio.Event()
                feed = FeedLoop(service, provider, clock, settings.fake_tick_seconds)
                task = asyncio.create_task(feed.run_forever(stop))
                try:
                    yield
                finally:
                    stop.set()
                    await task
                    await save_on_shutdown(service)
            finally:
                await db.close()
        finally:
            await admin.aclose()

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(build_app(), host=HOST, port=PORT)


if __name__ == "__main__":
    main()
