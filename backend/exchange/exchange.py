"""The practice exchange: order placement, modify and cancel (fills arrive in later tasks)."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Callable

from engine.calendar import SessionClock
from engine.nsecore import IST

from backend.exchange.charges import leg_charges
from backend.exchange.models import (
    Changes, ExchangeConfig, ExchangeState, Order, OrderRequest, OrderType, Product, Side,
    Status, Wallet,
)
from backend.exchange.rules import on_tick as price_on_tick

MAX_PRICE = 10_000_000
MAX_QTY = 10_000_000
MAX_WALLET = 1_000_000_000

_STOP_TYPES = (OrderType.SL, OrderType.SLM)


def _valid_qty(qty) -> bool:
    return isinstance(qty, int) and not isinstance(qty, bool) and 1 <= qty <= MAX_QTY


def _valid_number(p) -> bool:
    """A real, finite int/float no larger than MAX_PRICE in magnitude (never raises)."""
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        return False
    try:
        return math.isfinite(p) and abs(p) <= MAX_PRICE
    except OverflowError:
        return False


class Exchange:
    def __init__(self, config: ExchangeConfig, clock: SessionClock,
                 new_id: Callable[[str], str], state: ExchangeState | None = None):
        self._config = config
        self._clock = clock
        self._new_id = new_id
        self._state = state if state is not None else ExchangeState.empty()

    @property
    def state(self) -> ExchangeState:
        return self._state

    @staticmethod
    def _require_aware(now: datetime) -> datetime:
        """Reject naive datetimes; return `now` converted to IST."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be a timezone-aware datetime")
        return now.astimezone(IST)

    def open_wallet(self, user_id: str, amount: float, now: datetime) -> Changes:
        now = self._require_aware(now)
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise ValueError("amount must be a number")
        try:
            ok = math.isfinite(amount) and amount <= MAX_WALLET and round(amount, 2) > 0
        except OverflowError:
            ok = False
        if not ok:
            raise ValueError(f"amount must be between 0.01 and {MAX_WALLET}")
        amount = round(amount, 2)
        wallet = Wallet(self._new_id("w"), user_id, amount, amount, 0.0)
        self._state.wallets[wallet.id] = wallet
        return Changes(wallets=[wallet])

    def is_stale(self, symbol: str, now: datetime) -> bool:
        now = self._require_aware(now)
        tick = self._state.last_ticks.get(symbol)
        if tick is None:
            return True
        return (now - tick.at).total_seconds() > self._config.stale_seconds

    # ---- validation -------------------------------------------------------------

    def _validate(self, *, wallet_id: str, symbol: str, side: Side, product: Product,
                  type: OrderType, qty, limit_price, trigger_price, now: datetime,
                  exclude_order_id: str | None = None, entry_checks: bool = True
                  ) -> tuple[str | None, float, float | None, float | None]:
        """Return (reject reason or None, cash to block). The first failure wins.

        entry_checks=False skips the calendar and MIS cutoff checks (modify re-runs
        only checks 1, 3, 4, 6 and 8-11).
        """
        cfg, clock, st = self._config, self._clock, self._state
        if not _valid_qty(qty):
            return "Quantity must be a whole number of at least 1", 0.0, None, None
        if symbol not in cfg.universe:
            return "Symbol not in the playground list", 0.0, None, None
        if type in (OrderType.LIMIT, OrderType.SL) and limit_price is None:
            return "Limit price is required", 0.0, None, None
        if type in _STOP_TYPES and trigger_price is None:
            return "Trigger price is required", 0.0, None, None
        if ((type in (OrderType.MARKET, OrderType.SLM) and limit_price is not None)
                or (type in (OrderType.MARKET, OrderType.LIMIT) and trigger_price is not None)):
            return "Price not used by this order type", 0.0, None, None
        for p in (limit_price, trigger_price):
            if p is not None and not _valid_number(p):
                return "Invalid price", 0.0, None, None
        for p in (limit_price, trigger_price):
            if p is not None and p <= 0:
                return "Price must be greater than 0", 0.0, None, None
        for p in (limit_price, trigger_price):
            if p is not None and not price_on_tick(p, cfg.tick):
                return "Price must be a multiple of ₹0.05", 0.0, None, None
        if limit_price is not None:
            limit_price = round(round(limit_price / cfg.tick) * cfg.tick, 2)
        if trigger_price is not None:
            trigger_price = round(round(trigger_price / cfg.tick) * cfg.tick, 2)
        if entry_checks and not clock.calendar_loaded(now.date()):
            return f"Trading calendar for {now.year} is not loaded", 0.0, None, None
        if not clock.is_open(now):
            return "Market closed", 0.0, None, None
        if entry_checks and product == Product.MIS:
            if side == Side.BUY and not clock.mis_entries_allowed(now):
                return "Intraday entries close at 15:00", 0.0, None, None
            if side == Side.SELL and now >= clock.squareoff_at(now.date()):
                return "Intraday positions are being squared off", 0.0, None, None
        if self.is_stale(symbol, now):
            return "Price not live right now", 0.0, None, None
        ltp = st.last_ticks[symbol].ltp
        if type in _STOP_TYPES:
            if side == Side.SELL and not trigger_price < ltp:
                return "Trigger price already crossed", 0.0, None, None
            if side == Side.BUY and not trigger_price > ltp:
                return "Trigger price already crossed", 0.0, None, None
            if type == OrderType.SL:
                if side == Side.SELL and limit_price > trigger_price:
                    return "Limit must be on the far side of the trigger", 0.0, None, None
                if side == Side.BUY and limit_price < trigger_price:
                    return "Limit must be on the far side of the trigger", 0.0, None, None
        wallet = st.wallets[wallet_id]
        if side == Side.BUY:
            buffer = 1 + cfg.market_buffer_pct / 100
            if type in (OrderType.LIMIT, OrderType.SL):
                price = limit_price
            elif type == OrderType.SLM:
                price = trigger_price * buffer
            else:
                price = ltp * buffer
            rates = cfg.intraday if product == Product.MIS else cfg.delivery
            charges = leg_charges(Side.BUY, qty, price, rates)["total"]
            blocked = round(qty * price + charges, 2)
            if not (math.isfinite(charges) and math.isfinite(blocked)):
                return "Not enough free cash", 0.0, None, None
            available = wallet.free_cash
            if exclude_order_id is not None:
                available = round(available + st.orders[exclude_order_id].blocked_cash, 2)
            if blocked > available:
                return "Not enough free cash", 0.0, None, None
            return None, blocked, limit_price, trigger_price
        book = st.positions if product == Product.MIS else st.holdings
        held = book.get((wallet_id, symbol))
        held_qty = held.qty if held else 0
        pending = sum(o.qty for o in st.orders.values()
                      if o.status == Status.OPEN and o.side == Side.SELL
                      and o.wallet_id == wallet_id and o.symbol == symbol
                      and o.product == product and o.id != exclude_order_id)
        if qty > held_qty - pending:
            return "Not enough shares to sell", 0.0, None, None
        return None, 0.0, limit_price, trigger_price

    # ---- place / modify / cancel -------------------------------------------------

    def place(self, req: OrderRequest, now: datetime) -> Changes:
        now = self._require_aware(now)
        st = self._state
        for existing in st.orders.values():
            if (existing.user_id == req.user_id
                    and existing.client_order_id == req.client_order_id):
                return Changes(orders=[existing], notes=["duplicate"])
        if req.wallet_id not in st.wallets:
            raise ValueError(f"Unknown wallet {req.wallet_id}")
        order = Order(self._new_id("o"), req.user_id, req.wallet_id, req.client_order_id,
                      req.symbol, req.side, req.product, req.type, req.qty, req.limit_price,
                      req.trigger_price, Status.OPEN, now, now)
        if st.wallets[req.wallet_id].user_id != req.user_id:
            reason, blocked, limit, trigger = "Not your wallet", 0.0, None, None
        else:
            reason, blocked, limit, trigger = self._validate(
                wallet_id=req.wallet_id, symbol=req.symbol, side=req.side,
                product=req.product, type=req.type, qty=req.qty,
                limit_price=req.limit_price, trigger_price=req.trigger_price, now=now)
        st.orders[order.id] = order
        if reason is None:
            order.limit_price, order.trigger_price = limit, trigger
        else:
            order.qty = req.qty if _valid_qty(req.qty) else 0
            order.limit_price = self._clean_price(req.limit_price)
            order.trigger_price = self._clean_price(req.trigger_price)
        if reason is not None:
            order.status = Status.REJECTED
            order.reject_reason = reason
            return Changes(orders=[order])
        wallet = st.wallets[req.wallet_id]
        if req.side == Side.BUY:
            order.blocked_cash = blocked
            wallet.blocked_cash = round(wallet.blocked_cash + blocked, 2)
        return Changes(orders=[order], wallets=[wallet])

    def _clean_price(self, p) -> float | None:
        """A price that passes the basic checks, normalised to the tick; otherwise None."""
        if p is None or not _valid_number(p) or p <= 0 or not price_on_tick(p, self._config.tick):
            return None
        return round(round(p / self._config.tick) * self._config.tick, 2)

    def _owned_open(self, order_id: str, user_id: str) -> tuple[Order | None, Changes | None]:
        order = self._state.orders.get(order_id)
        if order is None:
            return None, Changes(notes=["Order not found"])
        if order.user_id != user_id:
            return None, Changes(notes=["Not your order"])
        if order.status != Status.OPEN:
            return None, Changes(notes=["Order is not open"])
        return order, None

    def cancel(self, order_id: str, user_id: str, now: datetime) -> Changes:
        now = self._require_aware(now)
        order, err = self._owned_open(order_id, user_id)
        if err is not None:
            return err
        wallet = self._state.wallets[order.wallet_id]
        wallet.blocked_cash = round(wallet.blocked_cash - order.blocked_cash, 2)
        order.blocked_cash = 0.0
        order.status = Status.CANCELLED
        order.updated_at = now
        return Changes(orders=[order], wallets=[wallet])

    def modify(self, order_id: str, user_id: str, now: datetime, qty: int | None = None,
               limit_price: float | None = None, trigger_price: float | None = None) -> Changes:
        now = self._require_aware(now)
        order, err = self._owned_open(order_id, user_id)
        if err is not None:
            return err
        if order.type == OrderType.MARKET:
            return Changes(notes=["Market orders cannot be modified"])
        new_qty = order.qty if qty is None else qty
        new_limit = order.limit_price if limit_price is None else limit_price
        new_trigger = order.trigger_price if trigger_price is None else trigger_price
        reason, blocked, new_limit, new_trigger = self._validate(
            wallet_id=order.wallet_id, symbol=order.symbol, side=order.side,
            product=order.product, type=order.type, qty=new_qty, limit_price=new_limit,
            trigger_price=new_trigger, now=now, exclude_order_id=order.id, entry_checks=False)
        if reason is not None:
            return Changes(notes=[reason])
        wallet = self._state.wallets[order.wallet_id]
        if order.side == Side.BUY:
            wallet.blocked_cash = round(wallet.blocked_cash - order.blocked_cash + blocked, 2)
            order.blocked_cash = blocked
        order.qty, order.limit_price, order.trigger_price = new_qty, new_limit, new_trigger
        order.updated_at = now
        return Changes(orders=[order], wallets=[wallet])
