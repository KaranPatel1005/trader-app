"""Catch-up after the backend was offline: replay 1-minute candles, worst case for the user.

Spec §6, "When the backend was offline". The money logic (cash and share checks, charges, FIFO
P&L, cancels, system square-off orders and their fills) is the Exchange's own; this module only
decides, minute by minute, which order fills and at what price.

Every symbol's candles are merged by minute and replayed in time order, date by date. Only
whole minutes inside the unseen window are replayed: a minute starting before the minute of
gap_start or before the symbol's last known price, or ending after gap_end, is not. Accepted
approximation: the rest of a partly seen first minute (one holding the last live tick) is not
replayed; Plan 3 picks gap_start/gap_end on minute boundaries where it can.
- Every trading day whose 15:30 is inside the gap, and every earlier day still holding MIS
  lots or OPEN orders, gets its full close, before the first minute of a later date or at the
  end: MIS lots still held (no 15:10 candle) are squared off at the day's last known price (its
  last candle close, or its last tick), its MIS orders are cancelled "MIS square-off", its other
  OPEN orders "Day ended", and the day is marked squared off and closed. Every symbol with
  activity on such a day must be passed in (an empty list means no candles).
- In a minute at or after 15:10, each symbol with a candle squares off its MIS lots dated that
  day at sell_fill(open), reusing a square-off already queued (never a second one).
- Then the OPEN orders of the symbols with a candle in that minute, across symbols: stops
  first (SL, SL-M), then LIMIT, then MARKET, each by placed_at. A stop fills at the worse of
  its trigger and the open; an SL only within its limit: if the open is beyond the limit it
  fills at the limit when the minute comes back to it, otherwise from the next minute.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from engine.core import IST

from backend.exchange.exchange import _order_key, _valid_number
from backend.exchange.models import Changes, Order, OrderType, PriceTick, Product, Side, Status
from backend.exchange.rules import buy_fill, sell_fill

if TYPE_CHECKING:
    from backend.exchange.exchange import Exchange

SOURCE = "catch_up"
NOTE = "Filled while the practice exchange was offline, using minute prices."
LAST_PRICE_NOTE = "Square-off used the last known price"

# Stops first, then limits, then market orders: when one minute touched both a stop and a
# target, the stop (the worse outcome for the user) fills first.
_GROUP = {OrderType.SL: 0, OrderType.SLM: 0, OrderType.LIMIT: 1, OrderType.MARKET: 2}
_MINUTE = timedelta(minutes=1)


def _prices(bar, tick: float) -> tuple | None:
    """(o, h, l, c) snapped to the tick, or None unless every value is valid like a live
    tick's (a finite number, at least one tick, at most MAX_PRICE) and the candle is
    consistent (l <= o, c <= h)."""
    out = []
    for v in (bar.o, bar.h, bar.l, bar.c):
        if not _valid_number(v) or v < tick:
            return None
        out.append(round(round(v / tick) * tick, 2))
    o, h, l, c = out
    if not l <= min(o, c) <= max(o, c) <= h:
        return None
    return o, h, l, c


def _minutes(ex: Exchange, bars_by_symbol: dict, gap_start: datetime,
             gap_end: datetime) -> tuple[dict, int]:
    """({minute: {symbol: (o, h, l, c)}}, skipped count).

    Ignored and not counted (expected input): candles on an already closed day, and candles
    that are not a whole minute inside the unseen window: the minute must start at or after
    the minute holding gap_start and at or after the symbol's last known price (a minute holding the last live
    tick was partly seen), and end at or before gap_end (a minute still forming at gap_end
    is left to the live feed). So overlapping calls never replay the past. Skipped and
    counted: candles not on a whole minute (second or microsecond not 0), outside the
    session, with invalid or inconsistent prices, or repeating a minute already taken for
    that symbol (the first one wins).
    """
    st, clock, tick = ex.state, ex._clock, ex._config.tick
    minutes: dict = {}
    skipped = 0
    first = gap_start.replace(second=0, microsecond=0)  # the minute holding gap_start
    for symbol, bars in bars_by_symbol.items():
        last = st.last_ticks.get(symbol)
        for bar in bars:
            t = bar.t.astimezone(IST)
            if not (first <= t and t + _MINUTE <= gap_end) or (
                    last is not None and t < last.at):
                continue
            if t.date().isoformat() in st.closed_days:
                continue
            if t.second or t.microsecond:  # not a 1-minute candle: never its own "minute"
                skipped += 1
                continue
            ohlc = _prices(bar, tick) if clock.is_open(t) else None
            slot = minutes.setdefault(t, {})
            if ohlc is None or symbol in slot:
                skipped += 1
                continue
            slot[symbol] = ohlc
    return {t: slot for t, slot in minutes.items() if slot}, skipped


def _days_to_close(ex: Exchange, gap_start: datetime, gap_end: datetime) -> list[date]:
    """Days this call closes: every trading day whose 15:30 is inside the gap, and every day
    whose close is before gap_end that still has MIS lots or OPEN orders."""
    st, clock = ex.state, ex._clock
    days = {lot.at.date() for pos in st.positions.values() for lot in pos.lots}
    days |= {o.placed_at.date() for o in st.orders.values() if o.status == Status.OPEN}
    days = {d for d in days if clock.close_at(d) < gap_end}
    d = gap_start.date()
    while d <= gap_end.date():
        if clock.is_trading_day(d) and gap_start <= clock.close_at(d) < gap_end:
            days.add(d)
        d += timedelta(days=1)
    return sorted(days)


def _require_symbols(ex: Exchange, bars_by_symbol: dict, days: list[date]) -> None:
    """Raise ValueError unless every symbol with MIS lots or OPEN orders on a day this call
    closes has an entry (an empty list means no candles)."""
    st, closing = ex.state, set(days)
    needed = {sym for (_, sym), pos in st.positions.items()
              if any(lot.at.date() in closing for lot in pos.lots)}
    needed |= {o.symbol for o in st.orders.values()
               if o.status == Status.OPEN and o.placed_at.date() in closing}
    missing = sorted(needed - set(bars_by_symbol))
    if missing:
        raise ValueError(f"catch-up closes a day with activity in symbols not given: {missing}")


def run(ex: Exchange, bars_by_symbol: dict, gap_start: datetime, gap_end: datetime) -> Changes:
    """Replay validated candles (see Exchange.catch_up_many).

    Raises ValueError, before any change, if a symbol the call must close is missing.
    """
    st, clock = ex.state, ex._clock
    days = _days_to_close(ex, gap_start, gap_end)
    _require_symbols(ex, bars_by_symbol, days)
    symbols = sorted(bars_by_symbol)
    minutes, skipped = _minutes(ex, bars_by_symbol, gap_start, gap_end)
    changes = Changes()
    for t in sorted(minutes):
        day = t.date()
        while days and days[0] < day:
            changes = changes.merge(_close_day(ex, symbols, days.pop(0), gap_start))
        slot = minutes[t]
        if t >= clock.squareoff_at(day):
            for symbol in sorted(slot):
                changes = changes.merge(_square_off(ex, symbol, day, t, slot[symbol][0]))
        orders = sorted((o for o in st.orders.values()
                         if o.status == Status.OPEN and o.symbol in slot
                         and o.placed_at.date() == day and o.placed_at <= t),
                        key=lambda o: (_GROUP[o.type], *_order_key(o)))
        for order in orders:
            if order.status == Status.OPEN:
                o, h, l, _ = slot[order.symbol]
                changes = changes.merge(_check_order(ex, order, t, o, h, l))
        for symbol, (_, _, _, c) in sorted(slot.items()):
            last = st.last_ticks.get(symbol)
            if last is None or last.at < t + _MINUTE:
                st.last_ticks[symbol] = PriceTick(symbol, c, t + _MINUTE)
    for d in days:
        changes = changes.merge(_close_day(ex, symbols, d, gap_start))
    if minutes:
        ex._advance_mark(max(minutes).date())
    if any(f.source == SOURCE for f in changes.fills):
        changes = changes.merge(Changes(notes=[NOTE]))
    if skipped:
        changes = changes.merge(Changes(notes=[f"Skipped {skipped} candles"]))
    return changes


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
        ref = max(trigger, o) if buy else min(trigger, o)  # the worse of trigger and open
        if order.type == OrderType.SL:
            order.triggered = True
            order.updated_at = t
            limit = order.limit_price
            if ref <= limit if buy else ref >= limit:
                price = ref  # fills this minute at the worse of trigger and open
            elif l <= limit if buy else h >= limit:
                price = ref = limit  # opened beyond the limit, came back within it later
            else:
                return Changes(orders=[order])  # its limit applies from the next minute
        else:
            price = (buy_fill if buy else sell_fill)(ref, cfg.slippage_pct, cfg.tick)
    else:  # LIMIT, or an SL that has already triggered
        limit = order.limit_price
        if not (l <= limit if buy else h >= limit):
            return Changes()
        ref = price = limit
    return _fill(ex, order, t, ref, round(price, 2))


def _ceil_minute(t: datetime) -> datetime:
    floor = t.replace(second=0, microsecond=0)
    return floor if floor == t else floor + _MINUTE


def _square_off(ex: Exchange, symbol: str, d: date, at: datetime,
                bar_open: float | None) -> Changes:
    """Square off `symbol`'s MIS lots for day `d` at `at`; does not mark squared_off_days.

    bar_open given (a candle at or after 15:10): only MIS orders placed on `d` and lots dated
    `d`, sold at sell_fill(bar_open); an existing square-off (e.g. queued live by on_time)
    waits for the first candle starting at or after its placed_at, rounded up to the minute.
    Otherwise (the day's close): MIS orders and lots dated `d` or earlier, sold at the day's
    last known price (_fill_squareoff). Never a second square-off for a wallet+symbol+day.
    """
    st, cfg = ex.state, ex._config

    def ours(day: date) -> bool:
        return day == d if bar_open is not None else day <= d

    changes = Changes()
    for order in ex._open_orders():
        if (order.symbol == symbol and order.product == Product.MIS and not order.square_off
                and ours(order.placed_at.date())):
            changes = changes.merge(ex._cancel_at_fill(order, st.wallets[order.wallet_id], at,
                                                       "MIS square-off"))
    existing = sorted((o for o in st.orders.values()
                       if o.square_off and o.symbol == symbol
                       and o.status in (Status.OPEN, Status.FILLED)
                       and o.client_order_id == ex._squareoff_id(d.isoformat(), symbol,
                                                                 o.wallet_id)),
                      key=_order_key)
    for (wallet_id, held_symbol), pos in sorted(st.positions.items()):
        qty = sum(lot.qty for lot in pos.lots if ours(lot.at.date()))
        if (held_symbol == symbol and qty > 0
                and not any(o.wallet_id == wallet_id for o in existing)):
            order = ex._new_squareoff(at, d, wallet_id, symbol, qty)
            changes = changes.merge(Changes(orders=[order]))
            existing.append(order)
    for order in existing:
        if order.status != Status.OPEN:
            continue
        if bar_open is not None:
            if at < _ceil_minute(order.placed_at):
                continue  # queued during this minute: fills from the next candle
            price = round(sell_fill(bar_open, cfg.slippage_pct, cfg.tick), 2)
            changes = changes.merge(_fill(ex, order, at, bar_open, price))
        else:
            ch = ex._fill_squareoff(order, at, d, same_day_price=True, source=SOURCE)
            if ch.fills:
                ch = ch.merge(Changes(notes=[LAST_PRICE_NOTE]))
            changes = changes.merge(ch)
    return changes


def _close_day(ex: Exchange, symbols: list[str], d: date, gap_start: datetime) -> Changes:
    """The full close of day `d` at max(D's 15:30, gap_start): square off each symbol's MIS
    lots of `d` (or earlier) at the day's last known price and cancel its user MIS orders
    "MIS square-off" (_square_off); then Exchange._close_day cancels the day's other OPEN
    orders "Day ended" (unless already closed); the day joins squared_off_days and
    closed_days and the mark advances to it."""
    st = ex.state
    at = max(ex._clock.close_at(d), gap_start)
    changes = Changes()
    for symbol in symbols:
        changes = changes.merge(_square_off(ex, symbol, d, at, None))
    day = d.isoformat()
    changes = changes.merge(ex._close_day(at, d, same_day_price=True,
                                          end_day=day not in st.closed_days))
    st.squared_off_days.add(day)
    st.closed_days.add(day)
    ex._advance_mark(d)
    return changes
