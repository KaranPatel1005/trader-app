"""WS /ws: live prices for watched symbols and the user's own events (Decision 5).

The Origin must be the web app's. The first message must be {"type":"auth","token":...} within
settings.ws_auth_timeout; then {"type":"ready"} is sent and the socket joins the hub (the
profile is re-checked once joined, closing 4403 if it was disabled meanwhile). The only
message after that is {"type":"watch","symbols":[...]}. The socket closes at the token's exp.
"""
import asyncio
import datetime as dt
import json
import logging

import anyio
import anyio.to_thread
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from backend.auth.tokens import InvalidToken
from backend.events import SEND_TIMEOUT_S, Hub, Subscription

log = logging.getLogger(__name__)

router = APIRouter()

MAX_WATCH = 50


class _Bad(Exception):
    """The message was not a JSON object."""


async def _receive(websocket: WebSocket) -> dict:
    """The next message as a dict; raises WebSocketDisconnect when the client left and _Bad
    when the message is not a JSON object."""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    text = message.get("text")
    if text is None and message.get("bytes") is not None:
        try:
            text = message["bytes"].decode()
        except UnicodeDecodeError:
            raise _Bad() from None
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        raise _Bad() from None
    if not isinstance(data, dict):
        raise _Bad()
    return data


class _Socket:
    """Sends and an idempotent close: closing twice, or after the client left, is a no-op."""

    def __init__(self, websocket: WebSocket):
        self.websocket = websocket
        self.closing = False
        self.closed = anyio.Event()  # set once the close frame went out (or the client left)

    async def send(self, message: dict) -> None:
        await self.websocket.send_json(message)

    async def close(self, code: int, reason: str) -> None:
        if self.closing or self.closed.is_set():
            return
        self.closing = True
        try:
            await self.websocket.close(code, reason)
        except Exception:
            pass  # the socket is already gone
        finally:
            self.closed.set()


async def _authenticate(websocket: WebSocket, sock: _Socket):
    """The (user, token exp) of a valid first message, or None after closing the socket."""
    app = websocket.app
    try:
        first = await asyncio.wait_for(_receive(websocket), app.state.settings.ws_auth_timeout)
    except WebSocketDisconnect:
        sock.closed.set()
        return None
    except (TimeoutError, _Bad):
        first = None
    token = first.get("token") if first is not None and first.get("type") == "auth" else None
    if not isinstance(token, str) or not token:
        await sock.close(4401, "Not signed in")
        return None
    try:
        claims = await anyio.to_thread.run_sync(app.state.verifier.verify, token)
    except InvalidToken:
        await sock.close(4401, "Not signed in")
        return None
    user = await app.state.profiles.get(claims.sub)
    if user is None:
        await sock.close(4403, "Account not set up")
        return None
    if user.disabled:
        await sock.close(4403, "Account disabled")
        return None
    return user, claims.exp


async def _watch(websocket: WebSocket, hub: Hub, sub: Subscription, sock: _Socket,
                 symbols: list) -> None:
    market = websocket.app.state.service.market()
    prices = {u["symbol"]: u for u in market["universe"]}
    kept: list[str] = []
    for s in symbols:
        if isinstance(s, str) and s in prices and s not in kept:
            kept.append(s)
            if len(kept) == MAX_WATCH:
                break
    async with sub.lock:  # in order with the hub's sends on this socket
        hub.watch(sub, kept)
        await asyncio.wait_for(sock.send({"type": "watching", "symbols": kept}),
                               SEND_TIMEOUT_S)
        for s in kept:
            if prices[s]["ltp"] is not None:
                await asyncio.wait_for(sock.send({"type": "price", "symbol": s,
                                                  "ltp": prices[s]["ltp"],
                                                  "at": prices[s]["at"]}), SEND_TIMEOUT_S)


async def _read_loop(websocket: WebSocket, hub: Hub, sub: Subscription, sock: _Socket) -> None:
    while True:
        try:
            message = await _receive(websocket)
        except WebSocketDisconnect:
            sock.closed.set()
            return
        except _Bad:
            message = {}
        symbols = message.get("symbols")
        if message.get("type") != "watch" or not isinstance(symbols, list):
            await sock.close(4400, "Bad message")
            return
        await _watch(websocket, hub, sub, sock, symbols)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    app = websocket.app
    if websocket.headers.get("origin") != app.state.settings.web_origin:
        await websocket.close(1008)  # before accept: the handshake is refused
        return
    await websocket.accept()
    sock = _Socket(websocket)
    signed_in = await _authenticate(websocket, sock)
    if signed_in is None:
        return
    user, exp = signed_in
    hub: Hub = app.state.hub
    try:
        await asyncio.wait_for(sock.send({"type": "ready"}), SEND_TIMEOUT_S)
    except Exception:
        await sock.close(1011, "send failed")
        return
    sub = hub.connect(user.id, sock.send)
    sub.close = sock.close
    # An admin may have disabled or removed the account after the check above but before the
    # socket joined the hub (so hub.disconnect_user missed it): check again now it is joined.
    again = await app.state.profiles.get(user.id)
    if again is None or again.disabled:
        await sock.close(4403, "Account not set up" if again is None else "Account disabled")
        hub.disconnect(sub)
        return
    delay = max(0.0, (exp - dt.datetime.now(dt.UTC)).total_seconds())
    try:
        async with anyio.create_task_group() as tg:
            async def read() -> None:
                try:
                    await _read_loop(websocket, hub, sub, sock)
                except Exception as e:
                    log.warning("WebSocket failed: %s", type(e).__name__)
                    await sock.close(1011, "Internal error")
                tg.cancel_scope.cancel()

            async def expire() -> None:
                await anyio.sleep(delay)
                await sock.close(4401, "Token expired")
                tg.cancel_scope.cancel()

            async def closed() -> None:  # closed by the hub (or anyone else)
                await sock.closed.wait()
                tg.cancel_scope.cancel()

            tg.start_soon(read)
            tg.start_soon(expire)
            tg.start_soon(closed)
    finally:
        hub.disconnect(sub)
