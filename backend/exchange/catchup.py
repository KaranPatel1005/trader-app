"""Catch-up after the backend was offline: replay 1-minute candles, worst case for the user.

Spec §6, "When the backend was offline". The money logic (cash and share checks, charges, FIFO
P&L, cancels, system square-off orders) is the Exchange's own; this module only decides, bar by
bar, which order fills and at what price.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from engine.nsecore import IST

from backend.exchange.models import Changes, Order, OrderType, PriceTick, Product, Side, Status
from backend.exchange.rules import buy_fill, sell_fill

if TYPE_CHECKING:
    from backend.exchange.exchange import Exchange

SOURCE = "catch_up"
NOTE = "Filled while the practice exchange was offline, using minute prices."

# Stops first, then limits, then market orders: when one minute touched both a stop and a
# target, the stop (the worse outcome for the user) fills first.
_GROUP = {OrderType.SL: 0, OrderType.SLM: 0, OrderType.LIMIT: 1, OrderType.MARKET: 2}


def _aware(t) -> bool:
    return isinstance(t, datetime) and t.tzinfo is not None and t.utcoffset() is not None


def _snap(value, tick: float) -> float | None:
    """`value` on the tick, or None if it is not a finite number of at least one tick."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        if not math.isfinite(value) or value <= 0:
            return None
        snapped = round(round(value / tick) * tick, 2)
    except OverflowError:
        return None
    return snapped if snapped >= tick else None


def _usable_bars(ex: Exchange, bars: list, gap_start: datetime, gap_end: datetime) -> list:
    """(t, o, h, l, c) for each bar to replay, in time order."""
    st, clock, tick = ex.state, ex._clock, ex._config.tick
    out = []
    for bar in sorted(bars, key=lambda b: b.t):
        t = bar.t.astimezone(IST)
        if not gap_start <= t < gap_end:
            continue
        if t.date().isoformat() in st.closed_days or not clock.is_open(t):
            continue
        ohlc = [_snap(v, tick) for v in (bar.o, bar.h, bar.l, bar.c)]
        if None in ohlc:
            continue
        o, h, l, c = ohlc
        if not l <= min(o, c) <= max(o, c) <= h:
            continue  # an inconsistent candle is not trusted
        out.append((t, o, h, l, c))
    return out


def run(ex: Exchange, symbol: str, bars: list, gap_start: datetime,
        gap_end: datetime) -> Changes:
    """Replay `bars` with gap_start <= bar.t < gap_end for `symbol` (times already IST-aware)."""
    for bar in bars:
        if not _aware(getattr(bar, "t", None)):
            raise ValueError("bar times must be timezone-aware datetimes")
    usable = _usable_bars(ex, bars, gap_start, gap_end)
    changes = Changes()
    for t, o, h, l, c in usable:
        if t >= ex._clock.squareoff_at(t.date()):
            changes = changes.merge(_square_off(ex, symbol, t, o))
        for order in _eligible(ex, symbol, t):
            if order.status == Status.OPEN:
                changes = changes.merge(_check_order(ex, order, t, o, h, l))
    if usable:
        t, c = usable[-1][0], usable[-1][4]
        last = ex.state.last_ticks.get(symbol)
        at = t + timedelta(minutes=1)
        if last is None or last.at < at:
            ex.state.last_ticks[symbol] = PriceTick(symbol, c, at)
        ex._advance_mark(t.date())
    if changes.fills:
        changes = changes.merge(Changes(notes=[NOTE]))
    return changes


def _eligible(ex: Exchange, symbol: str, t: datetime) -> list[Order]:
    """OPEN orders for `symbol` that this minute may fill: placed the same day (DAY validity)
    and no later than the minute's start. Stops, then limits, then market; each by placed_at."""
    orders = [o for o in ex.state.orders.values()
              if o.status == Status.OPEN and o.symbol == symbol
              and o.placed_at.date() == t.date() and o.placed_at <= t]
    return sorted(orders, key=lambda o: (_GROUP[o.type], o.placed_at))


def _fill(ex: Exchange, order: Order, t: datetime, ref: float, price: float) -> Changes:
    tick = PriceTick(order.symbol, ref, t)
    if order.side == Side.BUY:
        return ex._fill_buy(order, tick, price, source=SOURCE)
    return ex._fill_sell(order, tick, price, source=SOURCE)


def _check_order(ex: Exchange, order: Order, t: datetime, o: float, h: float,
                 l: float) -> Changes:
    cfg = ex._config
    buy = order.side == Side.BUY
    if order.type == OrderType.MARKET:
        ref = o
        price = (buy_fill if buy else sell_fill)(o, cfg.slippage_pct, cfg.tick)
    elif order.type == OrderType.SLM or (order.type == OrderType.SL and not order.triggered):
        trigger = order.trigger_price
        if not (h >= trigger if buy else l <= trigger):
            return Changes()
        if order.type == OrderType.SL:
            order.triggered = True  # its limit applies from the next minute
            order.updated_at = t
            return Changes(orders=[order])
        ref = max(trigger, o) if buy else min(trigger, o)
        price = (buy_fill if buy else sell_fill)(ref, cfg.slippage_pct, cfg.tick)
    else:  # LIMIT, or an SL that has already triggered
        limit = order.limit_price
        if not (l <= limit if buy else h >= limit):
            return Changes()
        ref = price = limit
    return _fill(ex, order, t, ref, round(price, 2))


def _square_off(ex: Exchange, symbol: str, t: datetime, o: float) -> Changes:
    """The missed 15:10 square-off for `symbol`: cancel its user MIS orders and sell each MIS
    position at sell_fill(this minute's open). Does not mark squared_off_days."""
    st, cfg, d = ex.state, ex._config, t.date()
    keys = [k for k in st.positions if k[1] == symbol]
    changes = ex._square_off(t, d, keys, symbol=symbol)
    price = round(sell_fill(o, cfg.slippage_pct, cfg.tick), 2)
    prefix = f"squareoff-{d.isoformat()}-{symbol}-"
    for order in ex._open_orders():
        if (order.square_off and order.product == Product.MIS and order.symbol == symbol
                and order.client_order_id.startswith(prefix) and order.placed_at <= t):
            changes = changes.merge(_fill(ex, order, t, o, price))
    return changes
