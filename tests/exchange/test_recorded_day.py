"""A deterministic recorded day: invariants of a full session, and state save/restore."""
import datetime as dt
import functools
import json
import math

import pytest

from backend.exchange import (
    Exchange, ExchangeConfig, OrderRequest, OrderType, PriceTick, Product, Side, Status,
    state_from_dict, state_to_dict,
)
from engine.calendar import SessionClock, load_holidays
from engine.core import IST, Bar

DAY = dt.date(2026, 12, 8)
NEXT = dt.date(2026, 12, 9)
BASES = {"TCS": 3900.0, "INFY": 1500.0, "HAL": 4200.0}
START_CASH = 500000.0
SESSION = 22500  # seconds from 09:15:00 to 15:30:00
TICK = 0.05


def at(d: dt.date, s: int) -> dt.datetime:
    """`s` seconds after 09:15:00 IST on `d`."""
    return dt.datetime.combine(d, dt.time(9, 15), tzinfo=IST) + dt.timedelta(seconds=s)


def sec(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return (h * 60 + m - (9 * 60 + 15)) * 60


def price(symbol: str, s: int) -> float:
    """The recorded price at second `s` (ticks every 2 s): base + 5 x sin(i/40), on the tick."""
    p = BASES[symbol] + 5 * math.sin((s // 2) / 40)
    return round(round(p / TICK) * TICK, 2)


def new_ids():
    counters: dict[str, int] = {}

    def new_id(prefix: str) -> str:
        counters[prefix] = counters.get(prefix, 0) + 1
        return f"{prefix}{counters[prefix]}"
    return new_id


def config():
    return ExchangeConfig(frozenset(BASES))


@functools.cache
def clock():
    return SessionClock(load_holidays())


def order(n, user, symbol, side, product, type, qty, limit=None, trigger=None):
    return OrderRequest(user, "w" + user[1:], f"{user}-{n}", symbol, Side(side),
                        Product(product), OrderType(type), qty, limit, trigger)


# Day D's script: second -> orders placed at that second (before that second's ticks).
SCRIPT_D = {
    sec("09:20"): [order(1, "u1", "TCS", "BUY", "MIS", "MARKET", 10)],
    sec("09:25"): [order(1, "u2", "INFY", "BUY", "CNC", "LIMIT", 20, limit=1496.0),  # fills
                   order(2, "u2", "HAL", "BUY", "CNC", "LIMIT", 5, limit=4180.0)],  # never fills
    sec("09:30"): [order(2, "u1", "TCS", "SELL", "MIS", "MARKET", 10)],
    sec("09:40"): [order(1, "u3", "HAL", "BUY", "MIS", "MARKET", 8)],
    sec("09:45"): [order(2, "u3", "HAL", "SELL", "MIS", "SL-M", 8, trigger=4196.0)],  # stop hit
    sec("10:00"): [order(3, "u2", "TCS", "BUY", "MIS", "MARKET", 5)],
    sec("10:30"): [order(4, "u2", "TCS", "SELL", "MIS", "MARKET", 5)],
    sec("11:00"): [order(3, "u1", "TCS", "BUY", "CNC", "MARKET", 3)],  # CNC held overnight
    sec("11:20"): [order(6, "u2", "INFY", "BUY", "CNC", "SL", 4, limit=1505.0, trigger=1504.0)],
    # Rests until 12:00:00, so with_gap() (offline 12:00-13:00) fills it from a candle.
    sec("11:59"): [order(5, "u2", "HAL", "BUY", "CNC", "LIMIT", 2, limit=4195.10)],
    sec("14:00"): [order(3, "u3", "INFY", "BUY", "MIS", "MARKET", 15)],  # left for square-off
}

# Day D+1's script.
SCRIPT_NEXT = {
    sec("09:30"): [order(10, "u1", "TCS", "SELL", "CNC", "MARKET", 3)],
    sec("10:00"): [order(11, "u3", "HAL", "BUY", "MIS", "MARKET", 4)],
    sec("10:20"): [order(12, "u3", "HAL", "SELL", "MIS", "MARKET", 4)],
}


class Log:
    """Everything the run returned, plus invariant violations seen along the way."""

    def __init__(self):
        self.fills: dict = {}
        self.trades: dict = {}
        self.orders: list = []
        self.violations: list[str] = []

    def take(self, changes):
        for f in changes.fills:
            self.fills[f.id] = f
        for t in changes.trades:
            self.trades[t.id] = t
        return changes


def check_invariants(ex, when, log):
    st = ex.state
    for w in st.wallets.values():
        open_blocked = sum(o.blocked_cash for o in st.orders.values()
                           if o.status == Status.OPEN and o.wallet_id == w.id)
        if abs(w.blocked_cash - open_blocked) > 0.005:
            log.violations.append(f"{when} {w.id} blocked {w.blocked_cash} != {open_blocked}")
        if w.cash < 0 or w.free_cash < 0 or w.blocked_cash < 0:
            log.violations.append(f"{when} {w.id} negative cash {w}")
    for book in (st.positions, st.holdings):
        for key, held in book.items():
            if held.qty <= 0 or any(lot.qty <= 0 for lot in held.lots):
                log.violations.append(f"{when} {key} bad quantity {held}")


def open_day(ex, d, log):
    for user in ("u1", "u2", "u3"):
        log.take(ex.open_wallet(user, START_CASH, at(d, 0) - dt.timedelta(minutes=15)))


def run(ex, d, script, log, start=0, stop=SESSION + 1, on_time_until=SESSION, skip=()):
    """Play seconds [start, stop) of day `d`: the script's orders, then a tick per symbol every
    2 s, then on_time every 5 s (only up to second `on_time_until`). Seconds in `skip` are
    offline: nothing happens."""
    for s in range(start, stop):
        if s in skip:
            continue
        now = at(d, s)
        for req in script.get(s, []):
            ch = log.take(ex.place(req, now))
            log.orders.append(ch.result)
        if s % 2 == 0:
            for symbol in sorted(BASES):
                log.take(ex.on_tick(PriceTick(symbol, price(symbol, s), now)))
        if s % 5 == 0 and s <= on_time_until:
            log.take(ex.on_time(now))
            check_invariants(ex, now, log)
    return ex


def fresh(new_id=None):
    return Exchange(config(), clock(), new_id or new_ids())


def full_day():
    ex, log = fresh(), Log()
    open_day(ex, DAY, log)
    run(ex, DAY, SCRIPT_D, log)
    return ex, log


@functools.cache
def recorded():
    return full_day()


def save_and_load(ex, new_id):
    """The state saved as JSON text and loaded into a new Exchange that goes on with the same
    id generator (ids are not part of the state)."""
    text = json.dumps(state_to_dict(ex.state), allow_nan=False)
    return Exchange(config(), clock(), new_id, state=state_from_dict(json.loads(text)))


# ---- the recorded day ---------------------------------------------------------------

def test_day_is_deterministic():
    ex1, log1 = full_day()
    ex2, log2 = full_day()
    assert state_to_dict(ex1.state) == state_to_dict(ex2.state)
    assert log1.fills == log2.fills and log1.trades == log2.trades


def test_script_exercises_every_case():
    ex, log = recorded()
    st = ex.state
    placed = {o.client_order_id: st.orders[o.id] for o in log.orders}
    assert all(o.status != Status.REJECTED for o in placed.values())
    assert placed["u2-1"].status == Status.FILLED  # limit that fills
    assert placed["u2-2"].status == Status.CANCELLED  # limit that never fills
    assert placed["u2-2"].reject_reason == "Day ended"
    assert placed["u3-2"].status == Status.FILLED and placed["u3-2"].triggered is False
    assert placed["u3-2"].type == OrderType.SLM
    assert placed["u2-6"].status == Status.FILLED and placed["u2-6"].triggered is True
    assert placed["u2-5"].status == Status.FILLED
    # The limit, stop and stop-limit orders rested first: none filled on its first tick.
    fill_at = {f.order_id: f.at for f in log.fills.values()}
    for cid in ("u2-1", "u2-5", "u3-2", "u2-6"):
        o = placed[cid]
        assert fill_at[o.id] > o.placed_at + dt.timedelta(seconds=2), cid
    squareoffs = [o for o in st.orders.values() if o.square_off]
    assert [(o.wallet_id, o.symbol, o.status) for o in squareoffs] == [
        ("w3", "INFY", Status.FILLED)]
    assert set(st.holdings) == {("w1", "TCS"), ("w2", "INFY"), ("w2", "HAL")}


def test_cash_is_conserved():
    ex, log = recorded()
    assert log.fills
    for w in ex.state.wallets.values():
        expected = w.start_amount
        for f in log.fills.values():
            if f.wallet_id != w.id:
                continue
            if f.side == Side.BUY:
                expected -= f.qty * f.price + f.charges["total"]
            else:
                expected += f.qty * f.price - f.charges["total"]
        assert w.cash == pytest.approx(expected, abs=0.01)


def test_blocked_cash_matches_open_orders():
    ex, log = recorded()
    assert [v for v in log.violations if "blocked" in v] == []
    assert all(w.blocked_cash == 0 for w in ex.state.wallets.values())
    assert not any(o.status == Status.OPEN for o in ex.state.orders.values())


def test_no_negative_cash_or_shares():
    ex, log = recorded()
    assert log.violations == []
    for book in (ex.state.positions, ex.state.holdings):
        assert all(lot.qty > 0 for held in book.values() for lot in held.lots)


def test_no_mis_left_after_close():
    ex, _ = recorded()
    st = ex.state
    assert st.positions == {}
    assert DAY.isoformat() in st.squared_off_days and DAY.isoformat() in st.closed_days
    assert not any(o.product == Product.MIS and o.status == Status.OPEN
                   for o in st.orders.values())


# ---- save / restore -------------------------------------------------------------------

def test_state_to_dict_is_json_safe_and_keeps_insertion_order():
    ex, _ = recorded()
    st = ex.state
    d = state_to_dict(st)
    json.dumps(d, allow_nan=False)
    assert [o["id"] for o in d["orders"]] == list(st.orders)
    assert [(h["wallet_id"], h["symbol"]) for h in d["holdings"]] == list(st.holdings)
    assert [w["id"] for w in d["wallets"]] == list(st.wallets)
    assert d["closed_days"] == sorted(d["closed_days"])
    assert d["holdings"][0]["lots"][0]["at"].endswith("+05:30")
    assert list(state_from_dict(d).orders) == list(st.orders)


def test_state_round_trip():
    ex, log = recorded()
    restored = state_from_dict(json.loads(json.dumps(state_to_dict(ex.state))))
    assert restored == ex.state
    first = next(iter(restored.holdings.values())).lots[0].at
    assert first.tzinfo is not None and first.utcoffset() == dt.timedelta(hours=5, minutes=30)

    # Interrupted at 12:00: save, load into a new Exchange, continue the day.
    cut = sec("12:00")
    ids = new_ids()
    ex2, log2 = fresh(ids), Log()
    open_day(ex2, DAY, log2)
    run(ex2, DAY, SCRIPT_D, log2, stop=cut)
    ex2 = save_and_load(ex2, ids)
    run(ex2, DAY, SCRIPT_D, log2, start=cut)
    assert state_to_dict(ex2.state) == state_to_dict(ex.state)
    assert log2.fills == log.fills and log2.trades == log.trades
    assert log2.violations == []


def two_days(save_between: bool):
    """Day D with an MIS position left: the engine stops at 15:00 (no tick or on_time after;
    a tick from 15:10 would run the square-off itself), then day D+1."""
    ids = new_ids()
    ex, log = fresh(ids), Log()
    open_day(ex, DAY, log)
    run(ex, DAY, SCRIPT_D, log, stop=sec("15:00") + 1)
    assert any(lot.at.date() == DAY for pos in ex.state.positions.values() for lot in pos.lots)
    assert DAY.isoformat() not in ex.state.closed_days
    if save_between:
        ex = save_and_load(ex, ids)
    run(ex, NEXT, SCRIPT_NEXT, log)
    return ex, log


def test_state_round_trip_across_days():
    ex1, log1 = two_days(save_between=False)
    ex2, log2 = two_days(save_between=True)
    st = ex2.state
    assert st.positions == {}
    assert {DAY.isoformat(), NEXT.isoformat()} <= st.closed_days
    assert st.latest_day == NEXT.isoformat()
    assert state_to_dict(ex2.state) == state_to_dict(ex1.state)
    assert log2.fills == log1.fills and log2.trades == log1.trades


def minute_bars(symbol: str, d: dt.date, first: int, last: int) -> list:
    """1-minute candles for seconds [first, last) built from the recorded ticks."""
    out = []
    for m in range(first, last, 60):
        prices = [price(symbol, s) for s in range(m, m + 60, 2)]
        out.append(Bar(at(d, m), prices[0], max(prices), min(prices), prices[-1], 1000))
    return out


def with_gap(save_after_catch_up: bool):
    """Day D, offline from 12:00 to 13:00, caught up from minute candles."""
    gap = range(sec("12:00"), sec("13:00"))
    ids = new_ids()
    ex, log = fresh(ids), Log()
    open_day(ex, DAY, log)
    run(ex, DAY, SCRIPT_D, log, stop=gap.start)
    bars = {symbol: minute_bars(symbol, DAY, gap.start, gap.stop) for symbol in sorted(BASES)}
    log.take(ex.catch_up_many(bars, at(DAY, gap.start), at(DAY, gap.stop)))
    if save_after_catch_up:
        ex = save_and_load(ex, ids)
    run(ex, DAY, SCRIPT_D, log, start=gap.stop)
    return ex, log


def test_state_round_trip_after_catch_up():
    ex1, log1 = with_gap(save_after_catch_up=False)
    ex2, log2 = with_gap(save_after_catch_up=True)
    assert any(f.source == "catch_up" for f in log1.fills.values())
    assert state_to_dict(ex2.state) == state_to_dict(ex1.state)
    assert log2.fills == log1.fills and log2.trades == log1.trades
    assert log2.violations == []


def test_state_from_dict_rejects_bad_input():
    ex, _ = recorded()
    good = state_to_dict(ex.state)

    missing = json.loads(json.dumps(good))
    del missing["latest_day"]
    with pytest.raises(ValueError):
        state_from_dict(missing)

    extra = json.loads(json.dumps(good))
    extra["surprise"] = 1
    with pytest.raises(ValueError):
        state_from_dict(extra)

    nan_cash = json.loads(json.dumps(good))
    nan_cash["wallets"][0]["cash"] = float("nan")
    with pytest.raises(ValueError):
        state_from_dict(nan_cash)

    nested_missing = json.loads(json.dumps(good))
    del nested_missing["holdings"][0]["lots"][0]["at"]
    with pytest.raises(ValueError):
        state_from_dict(nested_missing)

    wrong_type = json.loads(json.dumps(good))
    wrong_type["orders"][0]["qty"] = "10"
    with pytest.raises(ValueError):
        state_from_dict(wrong_type)

    naive = json.loads(json.dumps(good))
    naive["last_ticks"][0]["at"] = "2026-12-08T15:30:00"
    with pytest.raises(ValueError):
        state_from_dict(naive)


def test_state_to_dict_rejects_pipe_in_key():
    state = state_from_dict(state_to_dict(recorded()[0].state))  # a copy, safe to change
    held = state.holdings.pop(("w1", "TCS"))
    held.wallet_id = "w|1"
    state.holdings[("w|1", "TCS")] = held
    with pytest.raises(ValueError, match=r"\|"):
        state_to_dict(state)
