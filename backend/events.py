"""Per-user events from engine Changes, and the in-memory hub that fans them out to WebSockets.

`events_from_changes` is pure and returns plain JSON-safe data (never engine objects, which the
next engine call mutates). `Hub` holds the live subscriptions; a failing send drops that
subscription and never raises.
"""
import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import Enum

from backend.exchange import Changes, ExchangeState
from backend.exchange.catchup import NOTE

log = logging.getLogger(__name__)

Send = Callable[[dict], Awaitable[None]]

# A send (or close) slower than this counts as failed and the subscription is dropped.
SEND_TIMEOUT_S = 2.0


def _plain(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _record(obj) -> dict:
    return {f.name: _plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}


def _position_event(kind: str, key: tuple[str, str], user_id: str, book: dict) -> dict:
    live = book.get(key)
    wallet_id, symbol = key
    qty = live.qty if live is not None else 0
    return {"type": kind, "wallet_id": wallet_id, "symbol": symbol, "qty": qty,
            "avg_price": round(live.avg_price, 4) if qty else 0.0}


def events_from_changes(changes: Changes, state: ExchangeState) -> dict[str, list[dict]]:
    """Group the changes into events per user_id, in the order: orders, fills, wallets,
    positions, holdings, trades."""
    out: dict[str, list[dict]] = {}

    def add(user_id: str, event: dict) -> None:
        out.setdefault(user_id, []).append(event)

    for o in changes.orders:
        add(o.user_id, {"type": "order", "order": _record(o)})
    for f in changes.fills:
        ev = {"type": "fill", "fill": _record(f)}
        if f.source == "catch_up":
            ev["note"] = NOTE
        add(f.user_id, ev)
    for w in changes.wallets:
        add(w.user_id, {"type": "wallet", "wallet": {
            "id": w.id, "cash": w.cash, "blocked_cash": w.blocked_cash,
            "free_cash": w.free_cash}})
    for p in changes.positions:
        add(p.user_id, _position_event("position", (p.wallet_id, p.symbol), p.user_id,
                                       state.positions))
    for h in changes.holdings:
        add(h.user_id, _position_event("holding", (h.wallet_id, h.symbol), h.user_id,
                                       state.holdings))
    for t in changes.trades:
        add(t.user_id, {"type": "trade", "trade": _record(t)})
    return out


class Subscription:
    """One WebSocket connection. The route sets `close` (an async callable taking code and
    reason); until then closing is a no-op."""

    def __init__(self, user_id: str, send: Send):
        self.user_id = user_id
        self.send = send
        self.symbols: set[str] = set()
        self.lock = asyncio.Lock()  # serialises sends on this socket

        async def _noop(code: int, reason: str) -> None:
            return None

        self.close: Callable[[int, str], Awaitable[None]] = _noop


class Hub:
    def __init__(self) -> None:
        self._subs: set[Subscription] = set()

    def connect(self, user_id: str, send: Send) -> Subscription:
        sub = Subscription(user_id, send)
        self._subs.add(sub)
        return sub

    def disconnect(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def watch(self, sub: Subscription, symbols: list[str]) -> None:
        """Replace the symbols this subscription watches."""
        sub.symbols = set(symbols)

    async def _drop(self, sub: Subscription) -> None:
        """Forget a subscription whose send failed or timed out and close it best-effort."""
        self._subs.discard(sub)
        try:
            await asyncio.wait_for(sub.close(1011, "send failed"), SEND_TIMEOUT_S)
        except Exception:
            pass

    async def _deliver(self, sub: Subscription, messages: list[dict]) -> None:
        """Send messages to one subscription in order, one send at a time. Never raises."""
        async with sub.lock:
            for message in messages:
                if sub not in self._subs:
                    return
                try:
                    await asyncio.wait_for(sub.send(message), SEND_TIMEOUT_S)
                except Exception:
                    log.warning("dropping a failed WebSocket subscription")
                    await self._drop(sub)
                    return

    async def publish_user_events(self, events: dict[str, list[dict]]) -> None:
        await asyncio.gather(
            *(self._deliver(sub, events[sub.user_id])
              for sub in list(self._subs) if events.get(sub.user_id)),
            return_exceptions=True)

    async def publish_price(self, symbol: str, ltp: float, at: datetime) -> None:
        message = {"type": "price", "symbol": symbol, "ltp": ltp, "at": at.isoformat()}
        await asyncio.gather(
            *(self._deliver(sub, [message])
              for sub in list(self._subs) if symbol in sub.symbols),
            return_exceptions=True)

    async def publish_feed(self, delayed: bool) -> None:
        """Tell every subscription whether prices are delayed (sent when it changes)."""
        message = {"type": "feed", "delayed": delayed}
        await asyncio.gather(*(self._deliver(sub, [message]) for sub in list(self._subs)),
                             return_exceptions=True)

    async def disconnect_user(self, user_id: str, code: int, reason: str) -> None:
        subs = [s for s in self._subs if s.user_id == user_id]
        for sub in subs:
            self._subs.discard(sub)

        async def close(sub: Subscription) -> None:
            try:
                await asyncio.wait_for(sub.close(code, reason), SEND_TIMEOUT_S)
            except Exception:
                log.warning("closing a WebSocket subscription failed")

        await asyncio.gather(*(close(s) for s in subs), return_exceptions=True)
