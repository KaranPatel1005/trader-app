import datetime as dt
import math

import pytest

from backend.exchange.charges import INTRADAY, leg_charges
from backend.exchange.exchange import Exchange
from backend.exchange.models import Changes, Lot, Position, PriceTick, Side, Status
from backend.exchange.rules import sell_fill
from engine.calendar import SessionClock
from tests.exchange.conftest import ist

DAY = "2026-12-08"
T0 = ist(f"{DAY} 10:00")
SQ = ist(f"{DAY} 15:10")
CLOSE = ist(f"{DAY} 15:30")
NOTE = "Square-off used the last known price"


def secs(base: dt.datetime, s: int) -> dt.datetime:
    return base + dt.timedelta(seconds=s)


@pytest.fixture
def setup(config, clock, ids, req):
    def make(cash=100000, mis_qty=10):
        ex = Exchange(config, clock, ids)
        w = ex.open_wallet("u1", cash, ist(f"{DAY} 09:00")).wallets[0].id
        ex.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, T0)
        if mis_qty:
            ex.place(req("b1", "TCS", "BUY", "MIS", "MARKET", mis_qty), T0)
            ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 2)))
            assert ex.state.positions[(w, "TCS")].qty == mis_qty
        return ex, w
    return make


def squareoff_orders(ex):
    return [o for o in ex.state.orders.values() if o.square_off]


def test_squareoff_creates_sell_and_fills_on_next_tick(setup):
    ex, w = setup()
    ch = ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    assert o in ch.orders
    assert (o.side, o.product, o.type, o.qty, o.status) == (
        Side.SELL, "MIS", "MARKET", 10, Status.OPEN)
    assert o.client_order_id == f"squareoff-{DAY}-TCS-{w}"
    assert o.user_id == "u1" and o.wallet_id == w and o.blocked_cash == 0
    assert o.placed_at == SQ
    assert DAY in ex.state.squared_off_days
    ch = ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 3)))
    assert ex.state.orders[o.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions
    assert ch.positions[0].qty == 0
    assert len(ch.trades) == 1 and ch.trades[0].qty == 10
    assert ch.fills[0].price == sell_fill(3910.0, 0.05, 0.05)


def test_squareoff_is_once_per_day(setup):
    ex, w = setup()
    ex.on_time(SQ)
    n = len(ex.state.orders)
    ch = ex.on_time(secs(SQ, 5))
    assert ch == Changes()
    assert len(ex.state.orders) == n
    assert len(squareoff_orders(ex)) == 1


def test_squareoff_skips_existing_client_order_id(setup):
    ex, w = setup()
    ex.on_time(SQ)
    ex.state.squared_off_days.clear()
    ex.on_time(secs(SQ, 5))
    assert len(squareoff_orders(ex)) == 1


def test_open_sell_cancelled_when_squared_off(setup, req):
    ex, w = setup()
    sell = ex.place(req("s1", "TCS", "SELL", "MIS", "LIMIT", 10, limit=3990.0),
                    secs(T0, 5)).result
    buy = ex.place(req("b2", "TCS", "BUY", "MIS", "LIMIT", 5, limit=3800.0),
                   secs(T0, 6)).result
    assert ex.state.wallets[w].blocked_cash == buy.blocked_cash > 0
    ch = ex.on_time(SQ)
    for o in (sell, buy):
        stored = ex.state.orders[o.id]
        assert stored.status == Status.CANCELLED
        assert stored.reject_reason == "MIS square-off"
        assert stored.updated_at == SQ and stored.blocked_cash == 0
        assert stored in ch.orders
    assert ex.state.wallets[w].blocked_cash == 0
    ex.on_tick(PriceTick("TCS", 3995.0, secs(SQ, 3)))
    assert ex.state.orders[sell.id].status == Status.CANCELLED
    assert (w, "TCS") not in ex.state.positions
    ex.on_time(CLOSE)
    assert (w, "TCS") not in ex.state.positions


def test_close_fills_leftover_squareoff_at_last_price(setup):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    cash = ex.state.wallets[w].cash
    ch = ex.on_time(CLOSE)
    price = sell_fill(3900.0, 0.05, 0.05)
    assert ex.state.orders[o.id].status == Status.FILLED
    assert NOTE in ch.notes and ch.notes.count(NOTE) == 1
    [fill] = ch.fills
    assert fill.price == price and fill.source == "live" and fill.at == CLOSE
    charges = leg_charges(Side.SELL, 10, price, INTRADAY)
    assert fill.charges == charges
    assert len(ch.trades) == 1 and ch.trades[0].sell_price == price
    assert ch.positions[0].qty == 0 and ch.positions[0].lots == []
    assert ex.state.wallets[w].cash == round(cash + 10 * price - charges["total"], 2)
    assert DAY in ex.state.closed_days


def test_close_note_once_for_many_squareoffs(setup, config, req):
    ex, w = setup()
    ex.state.last_ticks["INFY"] = PriceTick("INFY", 1500.0, T0)
    ex.place(req("b9", "INFY", "BUY", "MIS", "MARKET", 3), T0)
    ex.on_tick(PriceTick("INFY", 1500.0, secs(T0, 2)))
    ex.on_time(SQ)
    assert len(squareoff_orders(ex)) == 2
    ch = ex.on_time(CLOSE)
    assert ch.notes.count(NOTE) == 1
    assert len(ch.fills) == 2 and not ex.state.positions


def test_close_without_last_tick_uses_newest_lot_price(setup, req):
    ex, w = setup(mis_qty=0)
    ex.state.positions[(w, "HAL")] = Position(w, "u1", "HAL",
                                              [Lot(2, 100.0, 1.0, T0), Lot(3, 110.0, 1.0, T0)])
    ex.on_time(SQ)
    ch = ex.on_time(CLOSE)
    assert ch.fills[0].price == sell_fill(110.0, 0.05, 0.05)
    assert (w, "HAL") not in ex.state.positions


def test_close_cancels_open_orders_and_releases_cash(setup, req):
    ex, w = setup(mis_qty=0)
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 5, limit=3800.0), T0).result
    assert o.blocked_cash > 0
    ch = ex.on_time(CLOSE)
    stored = ex.state.orders[o.id]
    assert stored.status == Status.CANCELLED and stored.reject_reason == "Day ended"
    assert stored.blocked_cash == 0 and stored.updated_at == CLOSE
    assert stored in ch.orders
    assert ex.state.wallets[w].blocked_cash == 0
    assert ex.state.wallets[w] in ch.wallets


def test_close_cancels_triggered_sl(setup, req):
    ex, w = setup(mis_qty=0)
    ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 10), T0)
    ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 2)))
    sl = ex.place(req("c2", "TCS", "SELL", "CNC", "SL", 10, limit=3845.0, trigger=3850.0),
                  secs(T0, 3)).result
    ex.on_tick(PriceTick("TCS", 3840.0, secs(T0, 4)))
    assert ex.state.orders[sl.id].triggered
    ex.on_time(CLOSE)
    assert ex.state.orders[sl.id].status == Status.CANCELLED
    assert ex.state.orders[sl.id].reject_reason == "Day ended"


def test_cnc_holdings_survive_close(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 4), secs(T0, 3))
    ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 5)))
    assert ex.state.holdings[(w, "TCS")].qty == 4
    ex.on_time(SQ)
    ex.on_time(CLOSE)
    assert ex.state.holdings[(w, "TCS")].qty == 4
    assert not any(o.square_off and o.product == "CNC" for o in ex.state.orders.values())


def test_before_squareoff_does_nothing(setup, req):
    ex, w = setup()
    o = ex.place(req("s1", "TCS", "SELL", "MIS", "LIMIT", 10, limit=3990.0),
                 secs(T0, 5)).result
    ch = ex.on_time(secs(SQ, -1))
    assert ch == Changes()
    assert ex.state.orders[o.id].status == Status.OPEN
    assert not squareoff_orders(ex) and not ex.state.squared_off_days


@pytest.mark.parametrize("when", ["2026-12-25 15:35", "2026-12-12 15:35"])  # holiday, Saturday
def test_non_trading_day_does_nothing(config, clock, ids, when):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 100000, ist(f"{DAY} 09:00"))
    ex.state.positions[("w1", "TCS")] = Position("w1", "u1", "TCS", [Lot(5, 3900.0, 1.0, ist(when) - dt.timedelta(hours=5))])
    ch = ex.on_time(ist(when))
    assert ch == Changes()
    assert not squareoff_orders(ex)
    assert not ex.state.squared_off_days and not ex.state.closed_days


def test_holiday_still_closes_earlier_day(setup):
    ex, w = setup()
    ch = ex.on_time(ist("2026-12-12 15:35"))  # Saturday
    assert (w, "TCS") not in ex.state.positions and len(ch.trades) == 1
    assert ex.state.closed_days == {DAY} == ex.state.squared_off_days


def test_calendar_not_loaded_returns_note(config, ids):
    ex = Exchange(config, SessionClock({"2026-01-26": "Republic Day"}), ids)
    ch = ex.on_time(ist("2027-03-03 15:35"))
    assert ch == Changes(notes=["Calendar not loaded"])


def test_first_call_after_close_squares_off_and_closes(setup):
    ex, w = setup()
    ch = ex.on_time(ist(f"{DAY} 15:35"))
    [o] = squareoff_orders(ex)
    assert ex.state.orders[o.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions
    assert ch.positions[0].qty == 0
    assert len(ch.trades) == 1 and ch.trades[0].qty == 10
    assert NOTE in ch.notes
    assert DAY in ex.state.squared_off_days and DAY in ex.state.closed_days


def test_second_call_after_close_changes_nothing(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 5, limit=3800.0), T0)
    ex.on_time(CLOSE)
    n = len(ex.state.orders)
    assert ex.on_time(secs(CLOSE, 60)) == Changes()
    assert len(ex.state.orders) == n


def test_naive_datetime_raises(setup):
    ex, w = setup()
    with pytest.raises(ValueError):
        ex.on_time(dt.datetime(2026, 12, 8, 15, 10))


def test_aware_non_ist_is_converted(setup):
    ex, w = setup()
    ex.on_time(SQ.astimezone(dt.timezone.utc))
    assert DAY in ex.state.squared_off_days
    assert squareoff_orders(ex)[0].placed_at == SQ


def _finite_non_negative(*values):
    for v in values:
        if v is None:
            continue
        assert math.isfinite(v) and v >= 0, v


def test_after_close_nothing_blocked_negative_or_non_finite(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 5, limit=3800.0), secs(T0, 3))
    ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 5, limit=3800.0), secs(T0, 4))
    ex.on_time(SQ)
    ch = ex.on_time(CLOSE)
    wallet = ex.state.wallets[w]
    assert wallet.blocked_cash == 0
    _finite_non_negative(wallet.cash, wallet.free_cash)
    for o in ex.state.orders.values():
        assert o.status != Status.OPEN
        _finite_non_negative(o.qty, o.blocked_cash, o.limit_price, o.trigger_price)
    for p in list(ex.state.positions.values()) + list(ex.state.holdings.values()):
        for lot in p.lots:
            _finite_non_negative(lot.qty, lot.price, lot.charges)
    for t in ch.trades:
        _finite_non_negative(t.qty, t.buy_price, t.sell_price, t.buy_charges, t.sell_charges)
        assert math.isfinite(t.gross) and math.isfinite(t.net)


# ---- fix round 1 -----------------------------------------------------------------

NEXT = "2026-12-09"


def test_missed_day_is_closed_next_morning(setup, req):
    ex, w = setup()
    c = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), secs(T0, 5)).result
    lot_price = ex.state.positions[(w, "TCS")].lots[-1].price
    now = ist(f"{NEXT} 09:20")
    ch = ex.on_time(now)
    [o] = squareoff_orders(ex)
    assert o.client_order_id == f"squareoff-{DAY}-TCS-{w}"
    assert o.placed_at == now and ex.state.orders[o.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions
    assert ch.fills[0].at == now
    # the last tick (10:00:02) is dated DAY, so its ltp is the reference
    assert ch.fills[0].price == sell_fill(3900.0, 0.05, 0.05)
    assert lot_price != ch.fills[0].price
    assert NOTE in ch.notes and len(ch.trades) == 1
    stored = ex.state.orders[c.id]
    assert stored.status == Status.CANCELLED and stored.reject_reason == "Day ended"
    assert ex.state.wallets[w].blocked_cash == 0
    assert DAY in ex.state.squared_off_days and DAY in ex.state.closed_days
    assert NEXT not in ex.state.closed_days


def test_missed_close_squareoff_closed_by_next_day_tick_at_day_price(setup):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    first = ist(f"{NEXT} 09:15") + dt.timedelta(seconds=1)
    ch = ex.on_tick(PriceTick("TCS", 3000.0, first))
    # D is closed before the D+1 tick is stored, so D's last ltp (3900) is the reference
    assert ex.state.orders[o.id].status == Status.FILLED
    assert [f.price for f in ch.fills] == [sell_fill(3900.0, 0.05, 0.05)]
    assert ch.fills[0].at == first and NOTE in ch.notes
    assert (w, "TCS") not in ex.state.positions
    assert DAY in ex.state.closed_days
    assert ex.on_time(ist(f"{NEXT} 09:20")) == Changes()


def test_order_never_filled_by_next_day_tick(setup, req):
    ex, w = setup(mis_qty=0)
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), T0).result
    ch = ex.on_tick(PriceTick("TCS", 3700.0, ist(f"{NEXT} 09:21")))
    assert ch.fills == []
    stored = ex.state.orders[o.id]
    assert stored.status == Status.CANCELLED and stored.reject_reason == "Day ended"
    assert (w, "TCS") not in ex.state.holdings
    assert ex.state.wallets[w].blocked_cash == 0


def test_lost_squared_off_day_keeps_open_squareoff(setup):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    ex.state.squared_off_days.clear()
    ex.on_time(secs(SQ, 5))
    assert squareoff_orders(ex) == [ex.state.orders[o.id]]
    assert ex.state.orders[o.id].status == Status.OPEN
    ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 10)))
    assert ex.state.orders[o.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions


def test_user_cannot_use_squareoff_client_id(setup, req):
    ex, w = setup()
    for cid in ("squareoff-x", f"squareoff-{DAY}-TCS-{w}"):
        o = ex.place(req(cid, "TCS", "BUY", "CNC", "LIMIT", 1, limit=100.0), secs(T0, 5)).result
        assert o.status == Status.REJECTED and o.reject_reason == "Invalid order"
    ex.on_time(SQ)
    [sq] = squareoff_orders(ex)
    ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 3)))
    assert ex.state.orders[sq.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions


def test_normal_path_close_does_not_fill_again(setup):
    ex, w = setup()
    ex.on_time(SQ)
    ch = ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 3)))
    assert len(ch.fills) == 1
    ch = ex.on_time(CLOSE)
    assert ch.fills == [] and ch.trades == [] and NOTE not in ch.notes


# ---- fix round 2 -----------------------------------------------------------------

def test_next_day_buy_does_not_hide_missed_day_lots(setup, req):
    ex, w = setup()  # D: MIS BUY 10, no on_time
    first = ist(f"{NEXT} 09:15") + dt.timedelta(seconds=1)
    ch = ex.on_tick(PriceTick("TCS", 3950.0, first))
    assert len(ch.trades) == 1 and ch.trades[0].qty == 10
    assert ch.trades[0].sell_price == sell_fill(3900.0, 0.05, 0.05)
    assert NOTE in ch.notes
    assert DAY in ex.state.squared_off_days and DAY in ex.state.closed_days
    ex.place(req("n1", "TCS", "BUY", "MIS", "MARKET", 1), secs(first, 1))
    ex.on_tick(PriceTick("TCS", 3950.0, secs(first, 2)))
    pos = ex.state.positions[(w, "TCS")]
    assert pos.qty == 1 and all(l.at.date().isoformat() == NEXT for l in pos.lots)


def test_next_day_sell_before_on_time_never_sells_missed_day_lots(setup, req):
    ex, w = setup()
    now = ist(f"{NEXT} 09:16")
    ch = ex.place(req("s1", "TCS", "SELL", "MIS", "MARKET", 4), now)
    # the missed-day close sold all 10 of D's shares at D's last price first
    [sq] = squareoff_orders(ex)
    assert sq.status == Status.FILLED and sq.qty == 10 and sq in ch.orders
    assert [t.qty for t in ch.trades] == [10]
    assert ch.trades[0].sell_price == sell_fill(3900.0, 0.05, 0.05)
    assert (w, "TCS") not in ex.state.positions
    assert ch.result.client_order_id == "s1"
    assert ch.result.status == Status.REJECTED  # nothing left to sell
    assert DAY in ex.state.closed_days


def test_earlier_day_scan_runs_once_per_date(setup, monkeypatch):
    ex, w = setup()
    calls = []
    real = ex._close_days_before
    monkeypatch.setattr(ex, "_close_days_before", lambda now: calls.append(now) or real(now))
    for s in range(1, 6):
        ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 10 + s)))
    assert calls == []  # DAY was already scanned by setup's own calls
    for m in (16, 17, 18):
        ex.on_tick(PriceTick("TCS", 3900.0, ist(f"{NEXT} 09:{m}")))
    assert len(calls) == 1 and ex._earlier_checked_for.isoformat() == NEXT


def test_restored_state_starts_with_empty_scan_cache(setup, config, clock, ids):
    ex, w = setup()
    ex2 = Exchange(config, clock, ids, state=ex.state)
    assert ex2._earlier_checked_for is None
    ch = ex2.on_time(ist(f"{NEXT} 09:20"))
    assert len(ch.trades) == 1 and DAY in ex2.state.closed_days


# ---- fix round 3 -----------------------------------------------------------------

def test_squareoff_cannot_be_cancelled_or_modified(setup):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    assert ex.cancel(o.id, "u1", secs(SQ, 1)) == Changes(notes=["System order cannot be changed"])
    assert ex.modify(o.id, "u1", secs(SQ, 1), qty=1) == Changes(
        notes=["System order cannot be changed"])
    stored = ex.state.orders[o.id]
    assert stored.status == Status.OPEN and stored.qty == 10 and stored.updated_at == SQ
    ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 3)))
    assert ex.state.orders[o.id].status == Status.FILLED
    assert (w, "TCS") not in ex.state.positions


def test_cancelled_squareoff_lots_still_closed_later(setup, req):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    o.status = Status.CANCELLED  # forced: the API no longer allows it
    ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 5)))
    ch = ex.on_time(CLOSE)  # safety net sells D's lots at the close
    assert (w, "TCS") not in ex.state.positions and NOTE in ch.notes
    # force a stale D lot past the close too, then trade on D+1
    ex.state.positions[(w, "TCS")] = Position(w, "u1", "TCS", [Lot(10, 3900.0, 1.0, T0)])
    nxt = ist(f"{NEXT} 09:20")
    ch = ex.on_tick(PriceTick("TCS", 3920.0, nxt))
    assert len(ch.trades) == 1 and ch.trades[0].qty == 10
    ex.place(req("b2", "TCS", "BUY", "MIS", "MARKET", 5), secs(nxt, 1))
    ex.on_tick(PriceTick("TCS", 3920.0, secs(nxt, 2)))
    ex.on_time(ist("2026-12-10 09:00"))
    assert not ex.state.positions
    assert {DAY, NEXT} <= ex.state.closed_days


def test_unknown_wallet_raises_before_closing_earlier_day(setup, req):
    ex, w = setup()
    with pytest.raises(ValueError):
        ex.place(req("x", "TCS", "BUY", "MIS", "MARKET", 1, wallet="nope"), ist(f"{NEXT} 09:16"))
    assert ex.state.closed_days == set()
    assert ex.state.positions[(w, "TCS")].qty == 10
    ch = ex.on_time(ist(f"{NEXT} 09:20"))
    assert len(ch.trades) == 1 and len(ch.fills) == 1
    assert DAY in ex.state.closed_days and (w, "TCS") not in ex.state.positions


def test_lot_requires_at():
    with pytest.raises(TypeError):
        Lot(1, 100.0, 1.0)


def test_place_and_tick_on_closed_date_are_rejected(setup, req):
    ex, w = setup(mis_qty=0)
    ex.on_time(CLOSE)
    late = secs(CLOSE, 60)
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), late).result
    assert o.status == Status.REJECTED and o.reject_reason == "Market closed"
    last = ex.state.last_ticks["TCS"]
    assert ex.on_tick(PriceTick("TCS", 3700.0, secs(late, 1))) == Changes()
    assert ex.state.last_ticks["TCS"] == last


def test_modify_on_closed_date_returns_market_closed(setup, req):
    ex, w = setup(mis_qty=0)
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), T0).result
    ex.state.closed_days.add(DAY)  # e.g. a restored state
    assert ex.modify(o.id, "u1", secs(T0, 5), limit_price=3790.0) == Changes(
        notes=["Market closed"])
    assert ex.state.orders[o.id].limit_price == 3800.0


def test_close_safety_net_sells_when_squareoff_fill_blocked(setup):
    ex, w = setup()
    ex.on_time(SQ)
    [o] = squareoff_orders(ex)
    o.qty = 99  # more than held: _fill_sell refuses it
    ch = ex.on_time(CLOSE)
    assert ex.state.orders[o.id].status == Status.CANCELLED
    assert (w, "TCS") not in ex.state.positions
    assert [t.qty for t in ch.trades] == [10] and NOTE in ch.notes


# ---- a tick at or after 15:10 runs the 15:10 step itself -----------------------------------

def test_tick_after_1510_without_on_time_never_fills_an_mis_entry(setup, req):
    """probe_time P2: an MIS BUY LIMIT placed 14:59:30 used to fill on a 15:12 tick."""
    ex, w = setup(cash=1_000_000, mis_qty=0)
    ex.on_tick(PriceTick("TCS", 100.0, ist(f"{DAY} 14:59")))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=95.0),
                 secs(ist(f"{DAY} 14:59"), 30)).result
    ch = ex.on_tick(PriceTick("TCS", 95.0, ist(f"{DAY} 15:12")))
    assert ch.fills == [] and ex.state.positions == {}
    assert o.status == Status.CANCELLED and o.reject_reason == "MIS square-off"
    assert o in ch.orders and ch.wallets[0].blocked_cash == 0
    assert DAY in ex.state.squared_off_days


def test_tick_at_1510_queues_squareoff_like_on_time(setup):
    ex, w = setup()
    ch = ex.on_tick(PriceTick("TCS", 3905.0, SQ))
    [o] = squareoff_orders(ex)
    assert o in ch.orders and o.placed_at == SQ and o.status == Status.OPEN
    assert ch.fills == []  # never fills on the tick that queued it (same instant)
    assert DAY in ex.state.squared_off_days
    assert ex.on_time(secs(SQ, 1)).orders == []  # on_time finds the step done
    ch = ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 2)))
    assert o.status == Status.FILLED and ch.fills[0].price == sell_fill(3910.0, 0.05, 0.05)
    assert squareoff_orders(ex) == [o]


def test_tick_at_1510_matches_on_time_then_tick(config, clock, req):
    from backend.exchange.serialize import state_to_dict

    def make():
        n = {}

        def new_id(p):
            n[p] = n.get(p, 0) + 1
            return f"{p}{n[p]}"
        ex = Exchange(config, clock, new_id)
        ex.open_wallet("u1", 100000, ist(f"{DAY} 09:00"))
        ex.on_tick(PriceTick("TCS", 3900.0, T0))
        ex.place(req("b1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
        ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 2)))
        return ex
    a, b = make(), make()
    a.on_tick(PriceTick("TCS", 3905.0, SQ))
    b.on_time(SQ)
    b.on_tick(PriceTick("TCS", 3905.0, SQ))
    for ex in (a, b):
        ex.on_tick(PriceTick("TCS", 3910.0, secs(SQ, 2)))
        ex.on_time(CLOSE)
    assert state_to_dict(a.state) == state_to_dict(b.state)
    assert a.state.positions == {}


def test_tick_before_1510_does_not_square_off(setup):
    ex, w = setup()
    ex.on_tick(PriceTick("TCS", 3905.0, secs(SQ, -1)))
    assert squareoff_orders(ex) == [] and DAY not in ex.state.squared_off_days
