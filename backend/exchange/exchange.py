"""The practice exchange: order placement, modify, cancel and live fills."""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Callable

from engine.calendar import SessionClock
from engine.core import IST, round_half_tick

from backend.exchange.charges import leg_charges
from backend.exchange.models import (
    Changes, ExchangeConfig, ExchangeState, Fill, Holding, Lot, Order, OrderRequest, OrderType,
    Position, PriceTick, Product, Side, Status, Trade, Wallet,
)
from backend.exchange.rules import buy_fill, limit_fill, sell_fill, stop_triggered
from backend.exchange.rules import on_tick as price_on_tick

MAX_PRICE = 10_000_000
MAX_QTY = 10_000_000
MAX_WALLET = 1_000_000_000
# Client order ids of system square-offs; place() rejects user orders that use it.
SQUAREOFF_PREFIX = "squareoff-"
# The MIS time-rule reject reasons (place and modify).
# _validate refusals that come before a price is known (bad fields), in its check order.
_BEFORE_PRICE = frozenset({
    "Invalid order", "Quantity must be a whole number of at least 1",
    "Symbol not in the playground list", "Limit price is required",
    "Trigger price is required", "Price not used by this order type", "Invalid price",
    "Price must be greater than 0", "Price must be a multiple of ₹0.05"})
MIS_ENTRY_CLOSED = "Intraday entries close at 15:00"
MIS_SQUARING_OFF = "Intraday positions are being squared off"

_STOP_TYPES = (OrderType.SL, OrderType.SLM)


def _share(total: float, done: int, take: int, whole: int) -> float:
    """The slice of `total` for units done..done+take out of `whole`, by cumulative rounding.

    Every slice is >= 0 and the slices of one split always add up exactly to `total`.
    """
    return round(round(total * (done + take) / whole, 2) - round(total * done / whole, 2), 2)


def _valid_qty(qty) -> bool:
    return isinstance(qty, int) and not isinstance(qty, bool) and 1 <= qty <= MAX_QTY


def _hashable(x) -> bool:
    try:
        hash(x)
    except TypeError:
        return False
    return True


def _member(enum, value):
    """`value` as a member of `enum`, or None if it is not one (never raises)."""
    try:
        return enum(value)
    except (ValueError, TypeError):
        return None


def _valid_id(x) -> bool:
    """A non-empty str without "|" (the save format joins wallet and symbol with it) that
    encodes as UTF-8."""
    if not isinstance(x, str) or not x or "|" in x:
        return False
    try:
        x.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _order_key(o) -> tuple:
    """Orders oldest first; seq breaks placed_at ties (never dict order)."""
    return (o.placed_at, o.seq)


def _valid_number(p) -> bool:
    """A real, finite int/float no larger than MAX_PRICE in magnitude (never raises)."""
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        return False
    try:
        return math.isfinite(p) and abs(p) <= MAX_PRICE
    except OverflowError:
        return False


class Exchange:
    """The practice exchange: one in-memory ExchangeState, changed only through these calls.

    Contract for the host (Plans 2-3; backend/exchange/README.md has the same rules):

    - One writer. Hold one lock (or run on one task) around each call, and serialise the
      Changes it returns before releasing it: the objects in a Changes are the engine's live
      Order/Wallet/Position objects, which the next call changes.
    - new_id(prefix) must return an id that is unique forever, across restarts (use UUIDs);
      ids are not part of the saved state. Every id goes through _take_id, which raises
      ValueError, before that entity is stored, for an invalid id (not a non-empty str
      without "|") or one already in wallets/orders. A call that raises this way may already
      have applied its earlier steps (e.g. the earlier-day close): discard this Exchange and
      reload from the last save.
    - Save model: write state_to_dict(exchange.state) in the same DB transaction as the
      Changes of the call, so the snapshot and the rows never diverge. Restart with
      Exchange(config, clock, new_id, state_from_dict(saved)).
    - Startup order: run catch_up_many over the whole offline gap, with gap_end on a whole
      minute, before any on_time, place, modify, cancel or on_tick. An earlier call would
      close the missed day at the last live price and catch-up would then skip its candles.
    - Growth: prune(before_day) drops finished orders of closed earlier days from the state.
      Duplicate client_order_id detection then covers only the orders still in the state:
      the host must enforce uniqueness of (user_id, client_order_id) itself (Plan 2: a
      Postgres unique constraint).
    - Answer a user from Changes.result; the lists may hold other users' entities.
    """

    def __init__(self, config: ExchangeConfig, clock: SessionClock,
                 new_id: Callable[[str], str], state: ExchangeState | None = None):
        self._config = config
        self._clock = clock
        self._new_id = new_id
        self._state = state if state is not None else ExchangeState.empty()
        # The date for which earlier days were last checked (a cache, not state).
        self._earlier_checked_for: date | None = None

    @property
    def state(self) -> ExchangeState:
        return self._state

    def _take_id(self, prefix: str, table: dict | None = None) -> str:
        """new_id(prefix), checked before anything is stored under it: a valid id (non-empty
        str without "|") not already a key of `table` (wallets or orders; fills and trades are
        not kept in the state, so only validity is checked for them). Raises ValueError."""
        new = self._new_id(prefix)
        if not _valid_id(new):
            raise ValueError(f"new_id({prefix!r}) returned an invalid id {new!r}: ids must be "
                             "non-empty strings without '|'")
        if table is not None and new in table:
            raise ValueError(f"new_id({prefix!r}) returned {new!r}, which is already in use: "
                             "new_id must be unique forever (use UUIDs)")
        return new

    @staticmethod
    def _require_aware(now: datetime) -> datetime:
        """Reject naive datetimes; return `now` converted to IST."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be a timezone-aware datetime")
        return now.astimezone(IST)

    def open_wallet(self, user_id: str, amount: float, now: datetime) -> Changes:
        now = self._require_aware(now)
        if not _valid_id(user_id):
            raise ValueError("user_id must be a non-empty string without '|'")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise ValueError("amount must be a number")
        try:
            ok = math.isfinite(amount) and amount <= MAX_WALLET and round(amount, 2) > 0
        except OverflowError:
            ok = False
        if not ok:
            raise ValueError(f"amount must be between 0.01 and {MAX_WALLET}")
        amount = round(amount, 2)
        wallet = Wallet(self._take_id("w", self._state.wallets), user_id, amount, amount, 0.0)
        self._state.wallets[wallet.id] = wallet
        return Changes(wallets=[wallet])

    def is_stale(self, symbol: str, now: datetime) -> bool:
        now = self._require_aware(now)
        tick = self._state.last_ticks.get(symbol) if _hashable(symbol) else None
        if tick is None:
            return True
        return (now - tick.at).total_seconds() > self._config.stale_seconds

    # ---- validation -------------------------------------------------------------

    def _validate(self, *, wallet_id: str, symbol: str, side: Side, product: Product,
                  type: OrderType, qty, limit_price, trigger_price, now: datetime,
                  exclude_order_id: str | None = None, check_calendar: bool = True,
                  check_stop_crossed: bool = True
                  ) -> tuple[str | None, float, float | None, float | None]:
        """Return (reject reason or None, cash to block, limit, trigger). The first failure wins.

        Check order: side/product/type are enum members; qty; symbol in the universe; required
        prices present; no unused price; prices valid, > 0 and on the tick; calendar loaded*;
        market open; MIS entry cutoff / square-off (_mis_cutoff_reason, place and modify);
        price live; stop not already crossed**; SL limit on the far side of the trigger; free
        cash (BUY) or free shares (SELL).

        * skipped when check_calendar=False (modify: an open order's day is already known to
          be a trading day; a closed market still answers "Market closed").
        ** skipped when check_stop_crossed=False (modify of an SL that has already triggered).
        """
        cfg, clock, st = self._config, self._clock, self._state
        side, product, type = _member(Side, side), _member(Product, product), _member(OrderType, type)
        if side is None or product is None or type is None:
            return "Invalid order", 0.0, None, None
        if not _valid_qty(qty):
            return "Quantity must be a whole number of at least 1", 0.0, None, None
        if not self._known_symbol(symbol):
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
        if check_calendar and not clock.calendar_loaded(now.date()):
            return f"Trading calendar for {now.year} is not loaded", 0.0, None, None
        if not clock.is_open(now):
            return "Market closed", 0.0, None, None
        cutoff = self._mis_cutoff_reason(side, product, now)
        if cutoff is not None:
            return cutoff, 0.0, None, None
        if self.is_stale(symbol, now):
            return "Price not live right now", 0.0, None, None
        ltp = st.last_ticks[symbol].ltp
        if type in _STOP_TYPES:
            if check_stop_crossed and side == Side.SELL and not trigger_price < ltp:
                return "Trigger price already crossed", 0.0, None, None
            if check_stop_crossed and side == Side.BUY and not trigger_price > ltp:
                return "Trigger price already crossed", 0.0, None, None
            if type == OrderType.SL:
                if side == Side.SELL and limit_price > trigger_price:
                    return "Limit must be on the far side of the trigger", 0.0, None, None
                if side == Side.BUY and limit_price < trigger_price:
                    return "Limit must be on the far side of the trigger", 0.0, None, None
        wallet = st.wallets[wallet_id]
        if side == Side.BUY:
            price, charges = self._leg_cost(side, product, type, qty, limit_price,
                                            trigger_price, ltp)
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

    def _leg_cost(self, side: Side, product: Product, type: OrderType, qty: int,
                  limit_price: float | None, trigger_price: float | None,
                  ltp: float) -> tuple[float, float]:
        """(price, charges of this leg at that price). A BUY blocks cash at the limit, or at
        the trigger / LTP plus the market buffer; a SELL uses the same price with no buffer."""
        cfg = self._config
        buffer = 1 + cfg.market_buffer_pct / 100 if side == Side.BUY else 1
        if type in (OrderType.LIMIT, OrderType.SL):
            price = limit_price
        elif type == OrderType.SLM:
            price = trigger_price * buffer
        else:
            price = ltp * buffer
        rates = cfg.intraday if product == Product.MIS else cfg.delivery
        return price, leg_charges(side, qty, price, rates)["total"]

    def preview(self, req: OrderRequest, now: datetime) -> tuple[str | None, float, float]:
        """(reason `place` would give right now or None, charges, cash needed) for `req`.
        Reads the state only: nothing is stored or changed. Charges and needs are filled in
        whenever the price is known, whatever the refusal (the market being closed included);
        they are 0.0 only for a refusal before the price is known (bad order fields) or a
        MARKET order with no tick. Needs is the cash a BUY would block, 0.0 for
        a SELL. Raises ValueError for a naive `now` or an unknown wallet."""
        now = self._require_aware(now)
        if not _hashable(req.wallet_id) or req.wallet_id not in self._state.wallets:
            raise ValueError(f"Unknown wallet {req.wallet_id}")
        checked = self._validate(
            wallet_id=req.wallet_id, symbol=req.symbol, side=req.side, product=req.product,
            type=req.type, qty=req.qty, limit_price=req.limit_price,
            trigger_price=req.trigger_price, now=now)[0]
        if checked in _BEFORE_PRICE:
            return checked, 0.0, 0.0
        reason = ("Market closed" if self._day_closed(now) or self._before_mark(now)
                  else checked)
        tick = self._config.tick
        limit, trigger = (None if p is None else round(round(p / tick) * tick, 2)
                          for p in (req.limit_price, req.trigger_price))
        side, product, type = (_member(Side, req.side), _member(Product, req.product),
                               _member(OrderType, req.type))
        last = self._state.last_ticks.get(req.symbol)
        if type == OrderType.MARKET and last is None:
            return reason, 0.0, 0.0
        price, charges = self._leg_cost(side, product, type, req.qty, limit, trigger,
                                        None if last is None else last.ltp)
        needs = round(req.qty * price + charges, 2) if side == Side.BUY else 0.0
        if not (math.isfinite(charges) and math.isfinite(needs)):
            return reason, 0.0, 0.0
        return reason, charges, needs

    def _mis_cutoff_reason(self, side: Side, product: Product, now: datetime) -> str | None:
        """The MIS time rule, for place and modify alike (spec: no new MIS entries after
        15:00): an MIS BUY once MIS entries are no longer allowed (15:00, or the day is
        already squared off), and an MIS SELL at or after the square-off time or once the day
        is squared off, are refused. None for CNC or inside the window."""
        if product != Product.MIS:
            return None
        squared = now.date().isoformat() in self._state.squared_off_days
        if side == Side.BUY and (squared or not self._clock.mis_entries_allowed(now)):
            return MIS_ENTRY_CLOSED
        if side == Side.SELL and (squared or now >= self._clock.squareoff_at(now.date())):
            return MIS_SQUARING_OFF
        return None

    # ---- place / modify / cancel -------------------------------------------------

    # Every public action first closes any earlier unclosed day, so nothing done today ever
    # touches an earlier day's MIS lots or orders. The returned Changes merges the action's
    # own changes with that close, which may touch other users' entities, so list order means
    # nothing: the order the caller acted on is Changes.result.

    # Everything that can raise runs before the earlier-day close, so its changes are never lost.

    # Date high-water mark: a public call stamped on a date before the latest call date seen is
    # refused (the exchange has moved on). Calls on the same date may arrive in any order.
    # catch_up is exempt: it replays the past by design.

    def _before_mark(self, now: datetime) -> bool:
        mark = self._state.latest_day
        return mark is not None and now.date().isoformat() < mark

    def _advance_mark(self, d: date) -> None:
        day = d.isoformat()
        if self._state.latest_day is None or day > self._state.latest_day:
            self._state.latest_day = day

    def place(self, req: OrderRequest, now: datetime) -> Changes:
        """Raises ValueError, before anything is stored, for a naive `now`, an unknown wallet
        or a user_id / wallet_id / client_order_id / symbol that is not a non-empty string
        without '|' (a malformed request is a caller bug, not a reject)."""
        now = self._require_aware(now)
        for name in ("user_id", "wallet_id", "client_order_id", "symbol"):
            if not _valid_id(getattr(req, name)):
                raise ValueError(f"{name} must be a non-empty string without '|'")
        if not _hashable(req.wallet_id) or req.wallet_id not in self._state.wallets:
            raise ValueError(f"Unknown wallet {req.wallet_id}")
        if self._before_mark(now):
            return self._place(req, now)  # rejected "Market closed"
        self._advance_mark(now.date())
        earlier = self._close_earlier_days(now)
        return self._place(req, now).merge(earlier)

    def _place(self, req: OrderRequest, now: datetime) -> Changes:
        st = self._state
        for existing in st.orders.values():
            if (not existing.square_off and existing.user_id == req.user_id
                    and existing.client_order_id == req.client_order_id):
                return Changes(orders=[existing], notes=["duplicate"], result=existing)
        order = Order(self._take_id("o", st.orders), req.user_id, req.wallet_id,
                      req.client_order_id,
                      req.symbol, _member(Side, req.side), _member(Product, req.product),
                      _member(OrderType, req.type), req.qty, req.limit_price,
                      req.trigger_price, Status.OPEN, now, now, seq=self._next_seq())
        if req.client_order_id.startswith(SQUAREOFF_PREFIX):
            reason, blocked, limit, trigger = "Invalid order", 0.0, None, None  # system-only ids
        elif st.wallets[req.wallet_id].user_id != req.user_id:
            reason, blocked, limit, trigger = "Not your wallet", 0.0, None, None
        elif self._day_closed(now) or self._before_mark(now):
            reason, blocked, limit, trigger = "Market closed", 0.0, None, None
        else:
            reason, blocked, limit, trigger = self._validate(
                wallet_id=req.wallet_id, symbol=req.symbol, side=req.side,
                product=req.product, type=req.type, qty=req.qty,
                limit_price=req.limit_price, trigger_price=req.trigger_price, now=now)
        st.orders[order.id] = order
        if reason is None:
            order.limit_price, order.trigger_price = limit, trigger
        else:
            order.symbol = req.symbol if self._known_symbol(req.symbol) else None
            order.qty = req.qty if _valid_qty(req.qty) else 0
            order.limit_price = self._clean_price(req.limit_price)
            order.trigger_price = self._clean_price(req.trigger_price)
        if reason is not None:
            order.status = Status.REJECTED
            order.reject_reason = reason
            return Changes(orders=[order], result=order)
        wallet = st.wallets[req.wallet_id]
        if order.side == Side.BUY:
            order.blocked_cash = blocked
            wallet.blocked_cash = round(wallet.blocked_cash + blocked, 2)
        return Changes(orders=[order], wallets=[wallet], result=order)

    def _next_seq(self) -> int:
        seq = self._state.order_seq
        self._state.order_seq = seq + 1
        return seq

    def _day_closed(self, now: datetime) -> bool:
        return now.date().isoformat() in self._state.closed_days

    def _known_symbol(self, symbol) -> bool:
        return isinstance(symbol, str) and symbol in self._config.universe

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
        if order.square_off:
            return None, Changes(notes=["System order cannot be changed"])
        if order.status != Status.OPEN:
            return None, Changes(notes=["Order is not open"])
        return order, None

    def _refuse_change(self, order_id, now: datetime) -> Changes | None:
        """The early answer for cancel/modify that must not touch state, or None."""
        if not _hashable(order_id):
            return Changes(notes=["Order not found"])
        if self._before_mark(now):
            return Changes(notes=["Market closed"])
        return None

    def cancel(self, order_id: str, user_id: str, now: datetime) -> Changes:
        now = self._require_aware(now)
        refused = self._refuse_change(order_id, now)
        if refused is not None:
            return refused
        self._advance_mark(now.date())
        earlier = self._close_earlier_days(now)
        return self._cancel(order_id, user_id, now).merge(earlier)

    def _cancel(self, order_id: str, user_id: str, now: datetime) -> Changes:
        order, err = self._owned_open(order_id, user_id)
        if err is not None:
            return err
        if self._day_closed(now):
            return Changes(notes=["Market closed"])
        wallet = self._state.wallets[order.wallet_id]
        wallet.blocked_cash = round(wallet.blocked_cash - order.blocked_cash, 2)
        order.blocked_cash = 0.0
        order.status = Status.CANCELLED
        order.updated_at = now
        return Changes(orders=[order], wallets=[wallet], result=order)

    def modify(self, order_id: str, user_id: str, now: datetime, qty: int | None = None,
               limit_price: float | None = None, trigger_price: float | None = None) -> Changes:
        now = self._require_aware(now)
        refused = self._refuse_change(order_id, now)
        if refused is not None:
            return refused
        self._advance_mark(now.date())
        earlier = self._close_earlier_days(now)
        return self._modify(order_id, user_id, now, qty, limit_price,
                            trigger_price).merge(earlier)

    def _modify(self, order_id: str, user_id: str, now: datetime, qty: int | None,
                limit_price: float | None, trigger_price: float | None) -> Changes:
        order, err = self._owned_open(order_id, user_id)
        if err is not None:
            return err
        if self._day_closed(now):
            return Changes(notes=["Market closed"])
        if order.type == OrderType.MARKET:
            return Changes(notes=["Market orders cannot be modified"])
        if (order.triggered and trigger_price is not None
                and trigger_price != order.trigger_price):
            return Changes(notes=["Order already triggered"])
        new_qty = order.qty if qty is None else qty
        new_limit = order.limit_price if limit_price is None else limit_price
        new_trigger = order.trigger_price if trigger_price is None else trigger_price
        reason, blocked, new_limit, new_trigger = self._validate(
            wallet_id=order.wallet_id, symbol=order.symbol, side=order.side,
            product=order.product, type=order.type, qty=new_qty, limit_price=new_limit,
            trigger_price=new_trigger, now=now, exclude_order_id=order.id,
            check_calendar=False, check_stop_crossed=not order.triggered)
        if reason is not None:
            return Changes(notes=[reason])
        wallet = self._state.wallets[order.wallet_id]
        if order.side == Side.BUY:
            wallet.blocked_cash = round(wallet.blocked_cash - order.blocked_cash + blocked, 2)
            order.blocked_cash = blocked
        order.qty, order.limit_price, order.trigger_price = new_qty, new_limit, new_trigger
        order.updated_at = now
        return Changes(orders=[order], wallets=[wallet], result=order)

    # ---- live fills --------------------------------------------------------------

    def on_tick(self, tick: PriceTick) -> Changes:
        """Store a live price and fill that symbol's OPEN orders, oldest first.

        A tick in the session at or after the square-off time of a day not yet squared off
        first runs that day's 15:10 step, as on_time would, so no MIS entry fills after 15:10
        while the host's on_time timer has not fired yet.
        """
        at = self._require_aware(tick.at)
        st, step = self._state, self._config.tick
        if not self._known_symbol(tick.symbol):
            return Changes()
        if not _valid_number(tick.ltp) or tick.ltp < step:
            return Changes()
        if self._before_mark(at):
            return Changes()  # the exchange has moved past that date
        last = st.last_ticks.get(tick.symbol)
        if last is not None and at < last.at:
            return Changes()
        if self._day_closed(at):
            return Changes()  # that day is already closed: the tick is ignored
        self._advance_mark(at.date())
        changes = self._close_earlier_days(at)  # before the tick is stored or fills anything
        ltp = round(round(tick.ltp / step) * step, 2)  # snap an off-tick price to the nearest tick
        tick = PriceTick(tick.symbol, ltp, at)
        st.last_ticks[tick.symbol] = tick
        if not self._clock.is_open(at):
            return changes
        changes = changes.merge(self._squareoff_step(at))
        open_orders = sorted((o for o in st.orders.values()
                              if o.status == Status.OPEN and o.symbol == tick.symbol),
                             key=_order_key)
        for order in open_orders:
            changes = changes.merge(self._check_order(order, tick))
        return changes

    def _check_order(self, order: Order, tick: PriceTick) -> Changes:
        if tick.at <= order.placed_at:
            return Changes()  # a tick from before (or at) placement never fills or triggers
        if tick.at.date() != order.placed_at.date():
            return Changes()  # DAY validity: an order only fills or triggers on its own day
        cfg, ltp = self._config, tick.ltp
        market = (buy_fill(ltp, cfg.slippage_pct, cfg.tick) if order.side == Side.BUY
                  else sell_fill(ltp, cfg.slippage_pct, cfg.tick))
        price, triggered_now = None, False
        if order.type == OrderType.MARKET:
            price = market
        elif order.type == OrderType.SLM:
            if stop_triggered(order.side, order.trigger_price, ltp):
                price = market
        else:
            if order.type == OrderType.SL and not order.triggered:
                if not stop_triggered(order.side, order.trigger_price, ltp):
                    return Changes()
                order.triggered = triggered_now = True
                order.updated_at = tick.at
            price = limit_fill(order.side, order.limit_price, ltp)
        if price is None:
            return Changes(orders=[order]) if triggered_now else Changes()
        price = round(price, 2)
        if order.side == Side.BUY:
            return self._fill_buy(order, tick, price)
        return self._fill_sell(order, tick, price)

    def _book(self, product: Product) -> dict:
        return self._state.positions if product == Product.MIS else self._state.holdings

    def _rates(self, product: Product):
        return self._config.intraday if product == Product.MIS else self._config.delivery

    def _book_changes(self, product: Product, item: Position | Holding) -> dict:
        return {"positions": [item]} if product == Product.MIS else {"holdings": [item]}

    def _cancel_at_fill(self, order: Order, wallet: Wallet, at: datetime, reason: str) -> Changes:
        wallet.blocked_cash = round(wallet.blocked_cash - order.blocked_cash, 2)
        order.blocked_cash = 0.0
        order.status = Status.CANCELLED
        order.updated_at = at
        order.reject_reason = reason
        return Changes(orders=[order], wallets=[wallet])

    @staticmethod
    def _record_fill(fill_id: str, order: Order, tick: PriceTick, price: float,
                     charges: dict, source: str) -> Fill:
        order.status = Status.FILLED
        order.updated_at = tick.at
        return Fill(fill_id, order.id, order.user_id, order.wallet_id, order.symbol,
                    order.side, order.product, order.qty, price, tick.ltp, tick.at, source,
                    charges)

    def _fill_buy(self, order: Order, tick: PriceTick, price: float,
                  source: str = "live") -> Changes:
        wallet = self._state.wallets[order.wallet_id]
        charges = leg_charges(Side.BUY, order.qty, price, self._rates(order.product))
        cost = round(order.qty * price + charges["total"], 2)
        released = round(wallet.blocked_cash - order.blocked_cash, 2)  # the order's cash freed
        if cost > round(wallet.cash - released, 2):
            return self._cancel_at_fill(order, wallet, tick.at,
                                        "Not enough free cash at the fill price")
        fill_id = self._take_id("f")  # before any change
        wallet.blocked_cash = released
        order.blocked_cash = 0.0
        wallet.cash = round(wallet.cash - cost, 2)
        book = self._book(order.product)
        key = (order.wallet_id, order.symbol)
        held = book.get(key)
        if held is None:
            cls = Position if order.product == Product.MIS else Holding
            held = book[key] = cls(order.wallet_id, order.user_id, order.symbol)
        held.lots.append(Lot(order.qty, price, charges["total"], tick.at, fill_id))
        fill = self._record_fill(fill_id, order, tick, price, charges, source)
        return Changes(orders=[order], fills=[fill], wallets=[wallet],
                       **self._book_changes(order.product, held))

    def _fill_sell(self, order: Order, tick: PriceTick, price: float,
                   source: str = "live") -> Changes:
        wallet = self._state.wallets[order.wallet_id]
        book = self._book(order.product)
        key = (order.wallet_id, order.symbol)
        held = book.get(key)
        if held is None or held.qty < order.qty:
            return self._cancel_at_fill(order, wallet, tick.at, "No shares left to sell")
        charges = leg_charges(Side.SELL, order.qty, price, self._rates(order.product))
        sell_total = charges["total"]
        # Every id before any change: one fill, one trade per FIFO lot the sell touches.
        fill_id, lots_touched, need = self._take_id("f"), 0, order.qty
        while need > 0:
            need -= held.lots[lots_touched].qty
            lots_touched += 1
        trade_ids = [self._take_id("t") for _ in range(lots_touched)]
        if len(set(trade_ids)) != len(trade_ids):
            raise ValueError(f"new_id('t') repeated an id within one fill: {trade_ids}")
        wallet.cash = round(wallet.cash + order.qty * price - sell_total, 2)
        fill = self._record_fill(fill_id, order, tick, price, charges, source)
        trades, sold = [], 0
        while sold < order.qty:
            lot = held.lots[0]
            take = min(lot.qty, order.qty - sold)
            buy_c = _share(lot.charges, lot.qty - take, take, lot.qty)  # total minus the part kept
            sell_c = _share(sell_total, sold, take, order.qty)
            sold += take
            gross = round(take * (price - lot.price), 2)
            trades.append(Trade(trade_ids[len(trades)], order.user_id, order.wallet_id,
                                order.symbol,
                                order.product, take, lot.price, price, buy_c, sell_c, gross,
                                round(gross - buy_c - sell_c, 2), fill.id, tick.at,
                                lot.at, lot.buy_fill_id))
            lot.charges = round(lot.charges - buy_c, 2)
            lot.qty -= take
            if lot.qty == 0:
                held.lots.pop(0)
        if held.qty == 0:
            del book[key]
        return Changes(orders=[order], fills=[fill], wallets=[wallet], trades=trades,
                       **self._book_changes(order.product, held))

    # ---- catch-up after downtime ---------------------------------------------------

    def catch_up(self, symbol: str, bars: list, gap_start: datetime,
                 gap_end: datetime) -> Changes:
        """catch_up_many for one symbol."""
        if not self._known_symbol(symbol):
            raise ValueError(f"Symbol not in the playground list: {symbol!r}")
        return self.catch_up_many({symbol: bars}, gap_start, gap_end)

    def catch_up_many(self, bars_by_symbol: dict, gap_start: datetime,
                      gap_end: datetime) -> Changes:
        """Replay 1-minute candles of every symbol, merged by minute, over [gap_start, gap_end)
        (see catchup.py).

        Raises ValueError, before any state change, for naive gap or bar times, a gap_end not
        on a whole minute, or a symbol outside the universe (or a missing symbol the call must
        close, see catchup.py). Exempt from the date high-water mark; advances it to the last
        processed bar's date.

        Plan 3 contract: on startup, accept live ticks only from the next minute boundary B
        after the feed connects, and catch up with gap_end = B, so no minute is half replayed
        and half live. (A partly seen first minute is still the documented approximation.)

        Startup order: after a restart, call catch_up_many over the whole offline gap (from
        the last saved moment to B, gap_end on a whole minute) BEFORE any on_time, place,
        modify, cancel or on_tick. Any of those, stamped on a later day, closes the missed
        day at its last live price first; catch-up then skips that day's candles as already
        closed, and the missed 15:10 square-off is no longer priced from its candle.
        """
        from backend.exchange import catchup  # catchup imports this module
        gap_start, gap_end = self._require_aware(gap_start), self._require_aware(gap_end)
        if gap_end.second or gap_end.microsecond:
            raise ValueError("gap_end must be on a whole minute")
        if not isinstance(bars_by_symbol, dict):
            raise ValueError("bars_by_symbol must be a dict of symbol -> bars")
        bars_by_symbol = {symbol: list(bars) for symbol, bars in bars_by_symbol.items()}
        for symbol, bars in bars_by_symbol.items():
            if not self._known_symbol(symbol):
                raise ValueError(f"Symbol not in the playground list: {symbol!r}")
            for bar in bars:
                t = getattr(bar, "t", None)
                if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
                    raise ValueError("bar times must be timezone-aware datetimes")
        changes = catchup.run(self, bars_by_symbol, gap_start, gap_end)
        self._earlier_checked_for = None  # state changed: rescan earlier days on the next call
        return changes

    # ---- end of session ----------------------------------------------------------

    def on_time(self, now: datetime) -> Changes:
        """Close any earlier unclosed day, then run today's 15:10 square-off and 15:30 close.

        Each step runs once per trading day (state.squared_off_days / state.closed_days).
        """
        now = self._require_aware(now)
        st, clock, d = self._state, self._clock, now.date()
        if self._before_mark(now):
            return Changes()  # the exchange has moved past that date
        self._advance_mark(d)
        changes = self._close_earlier_days(now)
        if not clock.calendar_loaded(d):
            return changes.merge(Changes(notes=["Calendar not loaded"]))
        if not clock.is_trading_day(d):
            return changes
        day = d.isoformat()
        changes = changes.merge(self._squareoff_step(now))
        if now >= clock.close_at(d) and day not in st.closed_days:
            changes = changes.merge(self._close_day(now, d, same_day_price=False))
            st.closed_days.add(day)
        return changes

    def _squareoff_step(self, now: datetime) -> Changes:
        """Today's 15:10 step, once per trading day (state.squared_off_days): cancel OPEN user
        MIS orders "MIS square-off" and queue a system SELL for each MIS position. The caller
        has checked that `now`'s date is a trading day."""
        st, d = self._state, now.date()
        day = d.isoformat()
        if now < self._clock.squareoff_at(d) or day in st.squared_off_days:
            return Changes()
        changes = self._square_off(now, d, sorted(st.positions))
        st.squared_off_days.add(day)
        return changes

    # ---- growth --------------------------------------------------------------------

    def prune(self, before_day: date) -> int:
        """Remove finished orders of closed earlier days from the state; return how many.

        An order goes when it is FILLED, CANCELLED or REJECTED and both its placed_at and
        updated_at dates are before `before_day` and closed: in state.closed_days, or not a
        trading day (a weekend or holiday order was rejected and nothing can touch it).
        OPEN orders, orders of an open day and every other part of the state (wallets,
        positions, holdings, ticks, day sets, latest_day, order_seq) are never touched, so
        the state still loads (seqs stay unique and below order_seq). Nothing is returned to
        persist: the host already saved those orders from earlier Changes; just save the new
        snapshot.

        Duplicate client_order_id detection (place returns the existing order) only sees
        orders still in the state. After a prune it is the host's job: Plan 2 keeps a
        unique constraint on (user_id, client_order_id) in Postgres and answers a retry of a
        pruned id from the database. Raises ValueError if before_day is not a date.
        """
        if not isinstance(before_day, date) or isinstance(before_day, datetime):
            raise ValueError("before_day must be a datetime.date")
        st, clock, cutoff = self._state, self._clock, before_day.isoformat()

        def closed(d: date) -> bool:
            day = d.isoformat()
            if day >= cutoff:
                return False
            return day in st.closed_days or (clock.calendar_loaded(d)
                                             and not clock.is_trading_day(d))

        gone = [oid for oid, o in st.orders.items()
                if o.status in (Status.FILLED, Status.CANCELLED, Status.REJECTED)
                and closed(o.placed_at.date()) and closed(o.updated_at.date())]
        for oid in gone:
            del st.orders[oid]
        return len(gone)

    # ---- host operations -----------------------------------------------------------
    # None of these advance the date mark or close days. Every check runs before any change,
    # so a refusal changes nothing.

    def retire_wallet(self, wallet_id: str) -> str | None:
        """Remove a finished wallet and all its orders (the host's reset). Returns None on
        success, or "Close open orders and positions first" (nothing changed) while the
        wallet has an OPEN order, a position or a holding. Raises ValueError for an unknown
        wallet."""
        st = self._state
        if not _hashable(wallet_id) or wallet_id not in st.wallets:
            raise ValueError(f"Unknown wallet {wallet_id!r}")
        if (any(o.wallet_id == wallet_id and o.status == Status.OPEN
                for o in st.orders.values())
                or any(w == wallet_id for w, _ in st.positions)
                or any(w == wallet_id for w, _ in st.holdings)):
            return "Close open orders and positions first"
        for oid in [oid for oid, o in st.orders.items() if o.wallet_id == wallet_id]:
            del st.orders[oid]
        del st.wallets[wallet_id]
        return None

    def remove_user(self, user_id: str) -> int:
        """Remove every wallet of `user_id` and every order, position and holding that has
        that user_id or belongs to one of those wallets (the host's delete user). Returns how
        many wallets it removed. order_seq, ticks and the day sets are untouched."""
        st = self._state
        wallets = {wid for wid, w in st.wallets.items() if w.user_id == user_id}
        for oid in [oid for oid, o in st.orders.items()
                    if o.user_id == user_id or o.wallet_id in wallets]:
            del st.orders[oid]
        for book in (st.positions, st.holdings):
            for key in [k for k, held in book.items()
                        if held.user_id == user_id or held.wallet_id in wallets]:
                del book[key]
        for wid in wallets:
            del st.wallets[wid]
        return len(wallets)

    def apply_split(self, symbol: str, num: int, den: int, now: datetime) -> Changes:
        """Apply a num:den split or bonus to every holding of `symbol` (the host's admin
        split/bonus): each lot gets qty*num//den shares at round(price*den/num, 2), keeping
        its charges, time and buy fill; the last tick's ltp is scaled the same way.

        Raises ValueError for a symbol outside the universe, or num/den that is not an int
        between 1 and 1000, or num == den. Refuses (result None, one note, nothing changed)
        when the date is before the mark, the market is open, the symbol has OPEN orders or
        MIS positions, or any lot would get part shares or more than MAX_QTY."""
        now = self._require_aware(now)
        if not self._known_symbol(symbol):
            raise ValueError(f"Symbol not in the playground list: {symbol!r}")
        for name, v in (("num", num), ("den", den)):
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 1000:
                raise ValueError(f"{name} must be a whole number between 1 and 1000")
        if num == den:
            raise ValueError("num and den must differ")
        st = self._state
        holdings = [h for (_, s), h in st.holdings.items() if s == symbol]
        lots = [lot for h in holdings for lot in h.lots]
        if self._before_mark(now):
            note = "The exchange has moved past that date"
        elif self._clock.is_open(now):
            note = "Market is open"
        elif any(o.status == Status.OPEN and o.symbol == symbol for o in st.orders.values()):
            note = f"Close open orders in {symbol} first"
        elif any(s == symbol for _, s in st.positions):
            note = f"Intraday positions in {symbol} are still open"
        elif any(lot.qty * num % den for lot in lots):
            note = "This ratio would leave part shares"
        elif any(lot.qty * num // den > MAX_QTY for lot in lots):
            note = "This ratio would make a holding too large"
        else:
            note = None
        if note is not None:
            return Changes(notes=[note])
        for lot in lots:
            lot.qty = lot.qty * num // den
            lot.price = round(lot.price * den / num, 2)
        last = st.last_ticks.get(symbol)
        if last is not None:
            ltp = round_half_tick(last.ltp * den / num, self._config.tick)
            st.last_ticks[symbol] = PriceTick(symbol, ltp, last.at)
        return Changes(holdings=holdings,
                       notes=[f"Applied {num}:{den} to {symbol} for {len(holdings)} holdings"])

    def _close_earlier_days(self, now: datetime) -> Changes:
        """Close earlier unclosed days; scanned at most once per calendar date of `now`."""
        if self._earlier_checked_for == now.date():
            return Changes()
        changes = self._close_days_before(now)
        self._earlier_checked_for = now.date()
        return changes

    def _close_days_before(self, now: datetime) -> Changes:
        """Close every earlier day that has OPEN orders or MIS lots, oldest first.

        Any MIS lot dated before today is stale and is always sold, even if its day is already
        in closed_days. The rest of a day's close (cancel user MIS orders, cancel OPEN orders
        "Day ended", mark the day sets) runs only for a day not yet closed.
        Never backdated: square-off orders are placed at `now` and fill at `now`.
        """
        st, today = self._state, now.date()
        days = {o.placed_at.date() for o in st.orders.values()
                if o.status == Status.OPEN and o.placed_at.date() < today}
        days |= {lot.at.date() for pos in st.positions.values() for lot in pos.lots
                 if lot.at.date() < today}
        changes = Changes()
        for d in sorted(days):
            day = d.isoformat()
            closed = day in st.closed_days
            if not closed:
                changes = changes.merge(self._square_off(now, d, []))
            changes = changes.merge(self._close_day(now, d, same_day_price=True,
                                                    end_day=not closed))
            st.squared_off_days.add(day)
            st.closed_days.add(day)
        return changes

    def _open_orders(self) -> list[Order]:
        return sorted((o for o in self._state.orders.values() if o.status == Status.OPEN),
                      key=_order_key)

    @staticmethod
    def _squareoff_id(day: str, symbol: str, wallet_id: str) -> str:
        return f"{SQUAREOFF_PREFIX}{day}-{symbol}-{wallet_id}"

    def _new_squareoff(self, now: datetime, d: date, wallet_id: str, symbol: str,
                       qty: int) -> Order:
        """A system MIS MARKET SELL, built here (never through place())."""
        st = self._state
        order = Order(self._take_id("o", st.orders), st.wallets[wallet_id].user_id, wallet_id,
                      self._squareoff_id(d.isoformat(), symbol, wallet_id), symbol, Side.SELL,
                      Product.MIS, OrderType.MARKET, qty, None, None, Status.OPEN, now, now,
                      blocked_cash=0.0, square_off=True, seq=self._next_seq())
        st.orders[order.id] = order
        return order

    def _square_off(self, now: datetime, d: date, keys: list) -> Changes:
        """Cancel OPEN user MIS orders placed on or before `d`; queue a SELL for each position."""
        st, changes, day = self._state, Changes(), d.isoformat()
        for order in self._open_orders():
            if (order.product == Product.MIS and not order.square_off
                    and order.placed_at.date() <= d):
                changes = changes.merge(self._cancel_at_fill(
                    order, st.wallets[order.wallet_id], now, "MIS square-off"))
        for wallet_id, symbol in keys:
            pos = st.positions.get((wallet_id, symbol))
            if pos is None or pos.qty <= 0:
                continue
            client_order_id = self._squareoff_id(day, symbol, wallet_id)
            if any(o.square_off and o.wallet_id == wallet_id and o.symbol == symbol
                   and o.client_order_id == client_order_id
                   and o.status in (Status.OPEN, Status.FILLED)
                   for o in st.orders.values()):
                continue
            order = self._new_squareoff(now, d, wallet_id, symbol, pos.qty)
            changes = changes.merge(Changes(orders=[order]))
        return changes

    def _fill_squareoff(self, order: Order, now: datetime, d: date,
                        same_day_price: bool, source: str = "live") -> Changes:
        """Fill a system square-off at `now` at sell_fill of the reference price.

        The reference is the last tick's ltp (only if it is dated `d` when same_day_price),
        else the newest lot's price. Stamped `now`, so a square-off created in the same call
        has fill.at == placed_at.
        """
        st, cfg = self._state, self._config
        last = st.last_ticks.get(order.symbol)
        held = st.positions.get((order.wallet_id, order.symbol))
        if last is not None and (not same_day_price or last.at.date() == d):
            ref = last.ltp
        elif held is not None and held.lots:
            ref = held.lots[-1].price
        else:
            return self._cancel_at_fill(order, st.wallets[order.wallet_id], now,
                                        "No shares left to sell")
        price = round(sell_fill(ref, cfg.slippage_pct, cfg.tick), 2)
        return self._fill_sell(order, PriceTick(order.symbol, ref, now), price, source)

    def _close_day(self, now: datetime, d: date, same_day_price: bool,
                   end_day: bool = True) -> Changes:
        """Fill day `d`'s leftover square-offs, sell any MIS lot still dated `d` or earlier,
        then (if end_day) cancel OPEN orders placed on or before `d` with "Day ended"."""
        st, changes, filled = self._state, Changes(), False
        prefix = f"{SQUAREOFF_PREFIX}{d.isoformat()}-"
        for order in self._open_orders():
            if order.square_off and order.client_order_id.startswith(prefix):
                ch = self._fill_squareoff(order, now, d, same_day_price)
                filled = filled or bool(ch.fills)
                changes = changes.merge(ch)
        # Safety net: no MIS lot dated `d` or earlier survives the close.
        for (wallet_id, symbol), pos in sorted(st.positions.items()):
            qty = sum(lot.qty for lot in pos.lots if lot.at.date() <= d)
            if qty <= 0:
                continue
            order = self._new_squareoff(now, d, wallet_id, symbol, qty)
            ch = Changes(orders=[order]).merge(
                self._fill_squareoff(order, now, d, same_day_price))
            filled = filled or bool(ch.fills)
            changes = changes.merge(ch)
        if filled:
            changes = changes.merge(Changes(notes=["Square-off used the last known price"]))
        if end_day:
            for order in self._open_orders():
                if order.placed_at.date() <= d:
                    changes = changes.merge(self._cancel_at_fill(
                        order, st.wallets[order.wallet_id], now, "Day ended"))
        return changes
