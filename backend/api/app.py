"""The FastAPI app: shared state, CORS for the web app's origin only, error mapping, routers.

Every money-changing route calls ExchangeService as the signed-in user. A Refused (or
SaveFailed) or an AdminError becomes its status with a plain {"detail": message}; anything
unexpected becomes a 500 "Internal error" with nothing internal in the body.
"""
import asyncio
import datetime as dt
import logging
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api import admin_ops, admin_users, me, orders, ws
from backend.auth.deps import ProfileSource
from backend.auth.supabase_admin import AdminError, SupabaseAdmin
from backend.auth.tokens import TokenVerifier
from backend.db.database import Database
from backend.events import Hub
from backend.service import ExchangeService, Refused
from backend.settings import Settings

log = logging.getLogger(__name__)

DB_PROBE_TIMEOUT_S = 2.0


@dataclass
class AppDeps:
    settings: Settings
    service: ExchangeService
    verifier: TokenVerifier
    profiles: ProfileSource
    db: Database
    hub: Hub
    admin: SupabaseAdmin | None = None


async def _refused(request: Request, e: Refused) -> JSONResponse:
    return JSONResponse({"detail": e.detail}, e.status)


async def _admin_error(request: Request, e: AdminError) -> JSONResponse:
    return JSONResponse({"detail": e.message}, e.status)


async def _internal(request: Request, e: Exception) -> JSONResponse:
    log.error("unhandled error on %s %s: %s", request.method, request.url.path,
              type(e).__name__)
    return JSONResponse({"detail": "Internal error"}, 500)


async def _db_ok(db: Database) -> bool:
    async def probe() -> None:
        async with db.connection() as conn:
            await conn.execute("select 1")

    try:
        await asyncio.wait_for(probe(), DB_PROBE_TIMEOUT_S)
    except Exception:
        return False
    return True


def calendar_warning(service: ExchangeService) -> str | None:
    """From 1 December, warn when next year's trading calendar is missing."""
    now = service.clock.now()
    next_year = now.year + 1
    if now.month == 12 and not service.session.calendar_loaded(dt.date(next_year, 1, 1)):
        return f"Trading calendar for {next_year} is not loaded"
    return None


def create_app(deps: AppDeps) -> FastAPI:
    app = FastAPI(title="Practice trading API")
    app.state.settings = deps.settings
    app.state.service = deps.service
    app.state.verifier = deps.verifier
    app.state.profiles = deps.profiles
    app.state.db = deps.db
    app.state.hub = deps.hub
    app.state.admin = deps.admin
    app.add_middleware(
        CORSMiddleware, allow_origins=[deps.settings.web_origin],
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"], allow_credentials=False)
    app.add_exception_handler(Refused, _refused)
    app.add_exception_handler(AdminError, _admin_error)
    app.add_exception_handler(Exception, _internal)

    @app.get("/health")
    async def health() -> dict:
        service = deps.service
        db_ok = await _db_ok(deps.db)
        catching_up = service.catching_up
        return {"status": "ok" if db_ok and not catching_up else "degraded", "db": db_ok,
                "catching_up": catching_up, "feed": service.feed_status(),
                "calendar_warning": calendar_warning(service)}

    app.include_router(me.router)
    app.include_router(orders.router)
    app.include_router(ws.router)
    app.include_router(admin_users.router)
    app.include_router(admin_ops.router)
    return app
