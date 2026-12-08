"""The FastAPI app: shared state, CORS for the web app's origin only, error mapping, routers.

Every money-changing route calls ExchangeService as the signed-in user. A Refused (or
SaveFailed) or an AdminError becomes its status with a plain {"detail": message}; a request
that fails validation becomes 422 {"detail": "Invalid request: <field>"} (never the input);
anything unexpected is caught by CatchAll, the outermost middleware (wrapping CORS), logged by
exception type only and answered 500 "Internal error" with the CORS headers, so nothing reaches
uvicorn's traceback logging. The API docs are served only in development (DEV_CLOCK_START set).
"""
import asyncio
import datetime as dt
import logging
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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


async def _invalid(request: Request, e: RequestValidationError) -> JSONResponse:
    """Name the first bad field only; the message and the input are never echoed."""
    errors = e.errors()
    loc = [str(part) for part in (errors[0].get("loc", ()) if errors else ())]
    field = ".".join(loc[1:]) if len(loc) > 1 else (loc[0] if loc else "")
    return JSONResponse({"detail": f"Invalid request: {field}" if field else "Invalid request"},
                        422)


class CatchAll:
    """Pure ASGI middleware, outermost (inside Starlette's ServerErrorMiddleware, wrapping CORS).
    An exception from the app is logged by type only; an HTTP request whose response has not
    started gets 500 {"detail": "Internal error"} with the CORS headers for the web origin.
    The exception never propagates, so uvicorn never logs its traceback (or message)."""

    def __init__(self, app: ASGIApp, web_origin: str):
        self.app = app
        self.web_origin = web_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] in ("http.response.start", "websocket.accept",
                                   "websocket.close"):
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as e:
            log.error("unhandled error on %s %s: %s", scope.get("method", "WS"),
                      scope.get("path", ""), type(e).__name__)
            if started:
                return
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1011})
                return
            headers = {"Vary": "Origin"}
            origin = dict(scope.get("headers") or []).get(b"origin", b"").decode("latin-1")
            if origin == self.web_origin:
                headers["Access-Control-Allow-Origin"] = self.web_origin
            response = JSONResponse({"detail": "Internal error"}, 500, headers=headers)
            await response(scope, receive, send)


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
    dev = deps.settings.dev_clock_start is not None
    app = FastAPI(title="Practice trading API", docs_url="/docs" if dev else None,
                  redoc_url="/redoc" if dev else None,
                  openapi_url="/openapi.json" if dev else None)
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
    app.add_middleware(CatchAll, web_origin=deps.settings.web_origin)  # added last: outermost
    app.add_exception_handler(Refused, _refused)
    app.add_exception_handler(AdminError, _admin_error)
    app.add_exception_handler(RequestValidationError, _invalid)

    @app.get("/health")
    async def health() -> dict:
        service = deps.service
        db_ok = await _db_ok(deps.db)
        catching_up = service.catching_up
        delayed = service.delayed(service.clock.now())
        # Public through the tunnel: no login internals or request counts (Decision 5).
        return {"status": "ok" if db_ok and not catching_up and not delayed else "degraded",
                "db": db_ok, "catching_up": catching_up, "delayed": delayed,
                "provider": service.provider_name,
                "calendar_warning": calendar_warning(service)}

    app.include_router(me.router)
    app.include_router(orders.router)
    app.include_router(ws.router)
    app.include_router(admin_users.router)
    app.include_router(admin_ops.router)
    return app
