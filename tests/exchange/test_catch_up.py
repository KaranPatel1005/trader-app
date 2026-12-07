import copy
import datetime as dt
import math

import pytest

from backend.exchange.exchange import Exchange
from backend.exchange.models import Changes, PriceTick, Side, Status
from backend.exchange.rules import buy_fill, sell_fill
from engine.core import Bar
from tests.exchange.conftest import ist

DAY = "2026-12-08"
NEXT = "2026-12-09"
T0 = ist(f"{DAY} 10:00")
NOTE = "Filled while the practice exchange was offline, using minute prices."
GAP_START = ist(f"{DAY} 10:02")
GAP_END = ist(f"{DAY} 15:30")


def secs(base: dt.datetime, s: int) -> dt.datetime:
    return base + dt.timedelta(seconds=s)


def bar(when: str, o, h, l, c, day=DAY):
    return Bar(ist(f"{day} {when}"), o, h, l, c, 1000)


@pytest.fixture
def setup(config, clock, ids, req):
    def make(cash=100000, mis_qty=0):
        ex = Exchange(config, clock, ids)
        w = ex.open_wallet("u1", cash, ist(f"{DAY} 09:00")).wallets[0].id
        ex.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, T0)
        ex.state.last_ticks["INFY"] = PriceTick("INFY", 1500.0, T0)
        if mis_qty:
            ex.place(req("b1", "TCS", "BUY", "MIS", "MARKET", mis_qty, wallet=w), T0)
            ex.on_tick(PriceTick("TCS", 3900.0, secs(T0, 2)))
            assert ex.state.positions[(w, "TCS")].qty == mis_qty
        return ex, w
    return make


# ---- the brief's tests -------------------------------------------------------------

def test_limit_fills_at_limit_when_low_touches(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 2, limit=3890.0), T0).result
    b = bar("10:05", 3900, 3905, 3888, 3895)
    ch = ex.catch_up("TCS", [b], GAP_START, GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.price == 3890.0 and f.source == "catch_up"
    assert f.at == b.t
    assert ex.state.orders[o.id].status == Status.FILLED
    lot = ex.state.holdings[(w, "TCS")].lots[0]
    assert lot.price == 3890.0 and lot.at == b.t
    assert ex.state.wallets[w].blocked_cash == 0


def test_stop_fills_at_worse_of_trigger_and_open(setup, req):
    ex, w = setup(mis_qty=10)
    o = ex.place(req("s1", "TCS", "SELL", "MIS", "SL-M", 10, trigger=3850.0),
                 secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("10:05", 3840, 3845, 3835, 3842)], GAP_START, GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.price == sell_fill(3840, 0.05, 0.05)
    assert (w, "TCS") not in ex.state.positions


def test_stop_before_target_in_same_minute(setup, req):
    ex, w = setup(mis_qty=10)
    target = ex.place(req("t1", "TCS", "SELL", "MIS", "LIMIT", 5, limit=3950.0),
                      secs(T0, 20)).result
    stop = ex.place(req("s1", "TCS", "SELL", "MIS", "SL-M", 5, trigger=3850.0),
                    secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("10:05", 3900, 3960, 3840, 3900)], GAP_START, GAP_END)
    assert [f.order_id for f in ch.fills] == [stop.id, target.id]
    assert ch.fills[0].price == sell_fill(3850, 0.05, 0.05) == 3848.05
    assert ch.fills[1].price == 3950.0


def test_sl_limit_applies_from_next_bar(setup, req):
    ex, w = setup(mis_qty=10)
    o = ex.place(req("s1", "TCS", "SELL", "MIS", "SL", 10, limit=3848.0, trigger=3850.0),
                 secs(T0, 30)).result
    # triggered, but the worse of trigger and open (3846) is beyond the limit: no fill yet
    ch = ex.catch_up("TCS", [bar("10:05", 3846, 3846, 3845, 3846)], GAP_START, GAP_END)
    assert ch.fills == [] and NOTE not in ch.notes
    assert ex.state.orders[o.id].triggered and ex.state.orders[o.id].status == Status.OPEN
    ch = ex.catch_up("TCS", [bar("10:06", 3846, 3849, 3840, 3845)],
                     ist(f"{DAY} 10:06"), GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.price == 3848.0


def test_missed_squareoff_uses_1510_open(setup, req):
    ex, w = setup(mis_qty=10)
    user = ex.place(req("s1", "TCS", "SELL", "MIS", "LIMIT", 10, limit=4500.0),
                    secs(T0, 30)).result
    infy = ex.place(req("i1", "INFY", "BUY", "MIS", "LIMIT", 1, limit=1400.0),
                    secs(T0, 30)).result
    bars = [bar("15:09", 3905, 3906, 3904, 3905), bar("15:10", 3910, 3915, 3908, 3912)]
    ch = ex.catch_up("TCS", bars, GAP_START, GAP_END)
    [f] = ch.fills
    assert f.price == sell_fill(3910, 0.05, 0.05) and f.at == bars[1].t
    assert f.source == "catch_up"
    sq = ex.state.orders[f.order_id]
    assert sq.square_off and sq.client_order_id == f"squareoff-{DAY}-TCS-{w}"
    assert sq.placed_at == bars[1].t
    assert (w, "TCS") not in ex.state.positions
    assert ex.state.orders[user.id].status == Status.CANCELLED
    assert ex.state.orders[user.id].reject_reason == "MIS square-off"
    assert ex.state.orders[infy.id].status == Status.OPEN  # other symbols untouched
    assert ex.state.squared_off_days == set()


def test_bars_outside_gap_ignored(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0).result
    gap_end = ist(f"{DAY} 10:05")
    bars = [bar("10:01", 3890, 3890, 3880, 3885), bar("10:05", 3890, 3890, 3880, 3885)]
    ch = ex.catch_up("TCS", bars, GAP_START, gap_end)
    assert ch.fills == []
    assert ex.state.orders[o.id].status == Status.OPEN
    assert ex.state.last_ticks["TCS"] == PriceTick("TCS", 3900.0, T0)


def test_note_added_once_per_call(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0)
    ex.place(req("c2", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3880.0), T0)
    bars = [bar("10:05", 3895, 3895, 3889, 3890), bar("10:06", 3890, 3890, 3875, 3880)]
    ch = ex.catch_up("TCS", bars, GAP_START, GAP_END)
    assert len(ch.fills) == 2
    assert ch.notes.count(NOTE) == 1
    ch = ex.catch_up("TCS", [bar("10:07", 3880, 3881, 3879, 3880)],
                     ist(f"{DAY} 10:07"), GAP_END)
    assert NOTE not in ch.notes


def test_last_tick_set_after_last_bar(setup, req):
    ex, w = setup()
    bars = [bar("10:06", 3901, 3902, 3900, 3901.1), bar("10:05", 3900, 3901, 3899, 3900)]
    ex.catch_up("TCS", bars, GAP_START, GAP_END)
    assert ex.state.last_ticks["TCS"] == PriceTick("TCS", 3901.1, ist(f"{DAY} 10:07"))


# ---- rulings ------------------------------------------------------------------------

def test_bar_starting_before_placement_does_not_fill(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0),
                 secs(T0, 30)).result
    early = bar("10:00", 3890, 3890, 3880, 3885)
    ch = ex.catch_up("TCS", [early], ist(f"{DAY} 10:00"), GAP_END)
    assert ch.fills == [] and ex.state.orders[o.id].status == Status.OPEN
    ch = ex.catch_up("TCS", [bar("10:01", 3890, 3890, 3880, 3885)],
                     ist(f"{DAY} 10:01"), GAP_END)
    assert ch.fills[0].order_id == o.id


def test_two_day_gap_keeps_day_validity_and_squares_off_on_day(setup, req):
    ex, w = setup(mis_qty=10)
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0),
                 secs(T0, 30)).result
    bars = [bar("15:10", 3910, 3915, 3905, 3912),
            bar("10:00", 3790, 3795, 3700, 3750, day=NEXT)]
    ch = ex.catch_up("TCS", bars, GAP_START, ist(f"{NEXT} 11:00"))
    [f] = ch.fills
    assert f.at == bars[0].t and f.price == sell_fill(3910, 0.05, 0.05)
    assert ex.state.orders[f.order_id].square_off
    # D's order never fills on D+1: D's close at the date boundary ends it
    assert ex.state.orders[o.id].status == Status.CANCELLED
    assert ex.state.orders[o.id].reject_reason == "Day ended"
    assert ex.state.orders[o.id] in ch.orders
    assert (w, "TCS") not in ex.state.holdings
    assert ex.state.latest_day == NEXT and DAY in ex.state.closed_days
    ch = ex.on_time(ist(f"{NEXT} 11:00"))
    assert ch.trades == [] and ex.state.wallets[w].blocked_cash == 0


def test_mis_buy_over_free_cash_is_cancelled(setup, req):
    ex, w = setup(cash=40000)
    o = ex.place(req("b1", "TCS", "BUY", "MIS", "MARKET", 10), secs(T0, 30)).result
    assert o.status == Status.OPEN
    ch = ex.catch_up("TCS", [bar("10:05", 4100, 4110, 4090, 4100)], GAP_START, GAP_END)
    assert ch.fills == []
    stored = ex.state.orders[o.id]
    assert stored.status == Status.CANCELLED
    assert stored.reject_reason == "Not enough free cash at the fill price"
    assert ex.state.wallets[w].blocked_cash == 0 and ex.state.wallets[w].cash == 40000


def test_market_order_fills_at_first_bar_open(setup, req):
    ex, w = setup()
    o = ex.place(req("b1", "TCS", "BUY", "CNC", "MARKET", 1), secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("10:05", 3920, 3930, 3910, 3925),
                             bar("10:06", 3800, 3930, 3790, 3925)], GAP_START, GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.at == ist(f"{DAY} 10:05") and f.price == 3922.0


def test_bad_bars_skipped(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0).result
    bad = [bar("10:05", float("nan"), 3890, 3880, 3885), bar("10:06", 0, 3890, 0, 3885),
           bar("10:07", 3890, float("inf"), 3880, 3885), bar("10:08", -5, 3890, 3880, 3885),
           bar("10:10", 1e12, 1e12, 1e12, 1e12),  # above MAX_PRICE
           bar("10:11", 3890, 3885, 3880, 3885),  # open above high: inconsistent
           bar("10:12", "3890", 3890, 3880, 3885), bar("10:13", None, 3890, 3880, 3885),
           bar("10:14", 0.01, 0.01, 0.01, 0.01)]  # below one tick
    before = copy.deepcopy(ex.state)
    ch = ex.catch_up("TCS", bad, GAP_START, GAP_END)
    assert ch == Changes(notes=["Skipped 9 candles"])
    assert ex.state == before
    ch = ex.catch_up("TCS", [bar("10:09", 3895.03, 3896, 3889.98, 3890.02)],
                     GAP_START, GAP_END)
    assert ch.fills[0].price == 3890.0  # l snapped to 3890.0 touches the limit


def test_bars_on_closed_day_skipped(setup, req):
    ex, w = setup()
    ex.state.closed_days.add(DAY)
    ch = ex.catch_up("TCS", [bar("10:05", 3900, 3901, 3899, 3900)], GAP_START, GAP_END)
    assert ch == Changes()
    assert ex.state.last_ticks["TCS"].at == T0


@pytest.mark.parametrize("case", ["naive_start", "naive_end", "symbol", "naive_bar"])
def test_catch_up_raises_and_changes_nothing(setup, req, case):
    ex, w = setup(mis_qty=10)
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), secs(T0, 30))
    before = copy.deepcopy(ex.state)
    bars = [bar("15:10", 3880, 3890, 3870, 3885)]
    start, end, symbol = GAP_START, GAP_END, "TCS"
    if case == "naive_start":
        start = start.replace(tzinfo=None)
    elif case == "naive_end":
        end = end.replace(tzinfo=None)
    elif case == "symbol":
        symbol = "NOPE"
    else:
        bars.append(Bar(dt.datetime(2026, 12, 8, 10, 5), 3880, 3890, 3870, 3885, 1))
    with pytest.raises(ValueError):
        ex.catch_up(symbol, bars, start, end)
    assert ex.state == before


def test_catch_up_then_on_time_keeps_money_consistent(setup, req):
    ex, w = setup(mis_qty=10)
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 2, limit=3850.0), secs(T0, 30))
    ex.place(req("c2", "TCS", "BUY", "CNC", "LIMIT", 2, limit=3700.0), secs(T0, 31))
    ex.place(req("c3", "INFY", "BUY", "CNC", "LIMIT", 3, limit=1400.0), secs(T0, 32))
    ex.place(req("s1", "TCS", "SELL", "MIS", "SL-M", 4, trigger=3860.0), secs(T0, 33))
    ex.place(req("s2", "TCS", "SELL", "MIS", "SL", 4, limit=3940.0, trigger=3945.0),
             secs(T0, 34))
    bars = [bar("10:05", 3880, 3890, 3845, 3850), bar("11:00", 3950, 3960, 3940, 3955),
            bar("15:10", 3900, 3905, 3895, 3900)]
    ex.catch_up("TCS", bars, GAP_START, ist(f"{DAY} 15:20"))
    ex.on_time(ist(f"{DAY} 15:20"))
    wallet = ex.state.wallets[w]
    open_buys = [o for o in ex.state.orders.values()
                 if o.status == Status.OPEN and o.side == Side.BUY]
    assert len(open_buys) == 2
    assert wallet.blocked_cash == round(sum(o.blocked_cash for o in open_buys), 2)
    for v in (wallet.cash, wallet.blocked_cash, wallet.free_cash):
        assert math.isfinite(v) and v >= 0
    for o in ex.state.orders.values():
        for v in (o.blocked_cash, o.limit_price, o.trigger_price):
            assert v is None or (math.isfinite(v) and v >= 0)
    for p in list(ex.state.positions.values()) + list(ex.state.holdings.values()):
        for lot in p.lots:
            assert math.isfinite(lot.price) and lot.price > 0 and lot.charges >= 0
    assert (w, "TCS") not in ex.state.positions


# ---- carry-in from Task 6 -------------------------------------------------------------

def test_date_high_water_mark_refuses_earlier_dates(setup, req, config, clock, ids):
    ex, w = setup()
    later = ist(f"{NEXT} 10:00")
    ex.on_tick(PriceTick("TCS", 3950.0, later))
    assert ex.state.latest_day == NEXT
    ex.place(req("b1", "TCS", "BUY", "MIS", "MARKET", 5), secs(later, 1))
    ex.on_tick(PriceTick("TCS", 3950.0, secs(later, 2)))
    assert ex.state.positions[(w, "TCS")].qty == 5
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3900.0),
                 secs(later, 5)).result
    before = copy.deepcopy(ex.state)
    early = ist(f"{DAY} 11:00")
    rejected = ex.place(req("c2", "TCS", "BUY", "MIS", "MARKET", 1), early).result
    assert rejected.status == Status.REJECTED and rejected.reject_reason == "Market closed"
    assert ex.modify(o.id, "u1", early, limit_price=3890.0) == Changes(notes=["Market closed"])
    assert ex.cancel(o.id, "u1", early) == Changes(notes=["Market closed"])
    assert ex.on_tick(PriceTick("INFY", 1400.0, early)) == Changes()
    assert ex.on_time(ist(f"{DAY} 15:30")) == Changes()  # never sells the NEXT lot
    del ex.state.orders[rejected.id]
    ex.state.order_seq -= 1  # the rejected order took a seq too
    assert ex.state == before
    # the mark lives in the state, so a restored exchange refuses too
    ex2 = Exchange(config, clock, ids, state=copy.deepcopy(ex.state))
    assert ex2.on_time(ist(f"{DAY} 15:30")) == Changes()
    assert ex2.state.positions[(w, "TCS")].qty == 5


def test_same_date_out_of_order_calls_still_work(setup, req):
    ex, w = setup()
    ex.on_tick(PriceTick("TCS", 3900.0, ist(f"{DAY} 10:05")))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0),
                 ist(f"{DAY} 10:04")).result
    assert o.status == Status.OPEN
    assert ex.modify(o.id, "u1", ist(f"{DAY} 10:03"), limit_price=3880.0).result is o
    assert ex.cancel(o.id, "u1", ist(f"{DAY} 10:02")).result.status == Status.CANCELLED


def test_catch_up_is_exempt_and_advances_mark(setup, req):
    ex, w = setup()
    ex.state.latest_day = NEXT  # catch-up replays the past by design
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0).result
    assert o.status == Status.REJECTED
    ex.state.latest_day = None
    o = ex.place(req("c2", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0).result
    ex.state.latest_day = NEXT
    ch = ex.catch_up("TCS", [bar("10:05", 3890, 3890, 3880, 3885)], GAP_START, GAP_END)
    assert ch.fills[0].order_id == o.id
    assert ex.state.latest_day == NEXT  # never moves backwards
    ex.state.latest_day = None
    ex.catch_up("TCS", [bar("10:06", 3890, 3890, 3880, 3885)], GAP_START, GAP_END)
    assert ex.state.latest_day == DAY


def test_mis_place_rejected_once_day_squared_off(setup, req):
    ex, w = setup(mis_qty=10)
    ex.on_time(ist(f"{DAY} 15:10"))
    b = ex.place(req("b2", "TCS", "BUY", "MIS", "MARKET", 1), ist(f"{DAY} 14:50")).result
    assert b.status == Status.REJECTED and b.reject_reason == "Intraday entries close at 15:00"
    ex.on_tick(PriceTick("TCS", 3900.0, ist(f"{DAY} 15:04")))
    s = ex.place(req("s2", "TCS", "SELL", "MIS", "MARKET", 1), ist(f"{DAY} 15:05")).result
    assert s.reject_reason == "Intraday positions are being squared off"
    c = ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 1), ist(f"{DAY} 15:05")).result
    assert c.status == Status.OPEN


def test_unhashable_ids_never_raise_type_error(setup, req):
    ex, w = setup(mis_qty=10)
    nxt = ist(f"{NEXT} 10:00")
    before = copy.deepcopy(ex.state)
    assert ex.cancel(["x"], "u1", nxt) == Changes(notes=["Order not found"])
    assert ex.modify({"x": 1}, "u1", nxt, qty=2) == Changes(notes=["Order not found"])
    with pytest.raises(ValueError, match="wallet_id must be a non-empty string"):
        ex.place(req("x", "TCS", "BUY", "MIS", "MARKET", 1, wallet=["w1"]), nxt)
    assert ex.state == before  # the earlier day was not closed by a refused call


# ---- fix round 1 ---------------------------------------------------------------------------

LAST_PRICE = "Square-off used the last known price"


def test_missed_day_without_1510_bar_sold_at_its_last_close_not_next_day(setup):
    ex, w = setup(mis_qty=10)  # repro t7b
    bars = [bar("14:00", 3900, 3905, 3895, 3900), bar("15:05", 3800, 3805, 3795, 3800),
            bar("09:15", 4200, 4210, 4190, 4200, day=NEXT),
            bar("15:10", 4500, 4505, 4495, 4500, day=NEXT)]
    ch = ex.catch_up("TCS", bars, ist(f"{DAY} 13:59"), ist(f"{NEXT} 15:30"))
    [f] = ch.fills
    assert f.price == sell_fill(3800, 0.05, 0.05) == 3798.10
    assert f.at == ist(f"{DAY} 15:30") and f.source == "catch_up"
    sq = ex.state.orders[f.order_id]
    assert sq.square_off and sq.client_order_id == f"squareoff-{DAY}-TCS-{w}"
    assert [o.client_order_id for o in ex.state.orders.values() if o.square_off] == [
        sq.client_order_id]
    assert LAST_PRICE in ch.notes and NOTE in ch.notes
    assert (w, "TCS") not in ex.state.positions
    assert ex.state.last_ticks["TCS"].ltp == 4500.0


@pytest.mark.parametrize("with_day_bar", [True, False])
def test_missed_day_close_uses_day_price_before_next_day(setup, with_day_bar):
    ex, w = setup(mis_qty=10)  # repro t7d
    bars = [bar("09:15", 4200, 4210, 4190, 4200, day=NEXT)]
    if with_day_bar:
        bars.insert(0, bar("15:05", 3800, 3805, 3795, 3800))
    ch = ex.catch_up("TCS", bars, ist(f"{DAY} 15:00"), ist(f"{NEXT} 09:20"))
    [f] = ch.fills
    ref = 3800 if with_day_bar else 3900  # D's last candle close, else D's last tick
    assert f.price == sell_fill(ref, 0.05, 0.05)
    assert (w, "TCS") not in ex.state.positions
    ch = ex.on_time(ist(f"{NEXT} 09:20"))
    assert ch.fills == [] and ex.state.positions == {}


def test_gap_ending_after_close_squares_off_that_day(setup, req):
    ex, w = setup(mis_qty=10)
    user = ex.place(req("s1", "TCS", "SELL", "MIS", "LIMIT", 10, limit=4500.0),
                    secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("14:00", 3880, 3885, 3875, 3880)], GAP_START,
                     ist(f"{DAY} 15:31"))
    assert [f.price for f in ch.fills] == [sell_fill(3880, 0.05, 0.05)]
    assert ex.state.orders[user.id].reject_reason == "MIS square-off"
    assert ex.state.squared_off_days == ex.state.closed_days == {DAY}


@pytest.mark.parametrize("order", [("TCS", "INFY"), ("INFY", "TCS")])
def test_catch_up_many_replays_symbols_in_time_order(config, clock, ids, req, order):
    ex = Exchange(config, clock, ids)  # repro t7c
    w = ex.open_wallet("u1", 10100, ist(f"{DAY} 09:00")).wallets[0].id
    ex.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, T0)
    ex.state.last_ticks["INFY"] = PriceTick("INFY", 1500.0, T0)
    ex.place(req("i0", "INFY", "BUY", "CNC", "MARKET", 4), T0)
    ex.on_tick(PriceTick("INFY", 1500.0, secs(T0, 2)))
    stop = ex.place(req("t", "TCS", "BUY", "CNC", "SL-M", 1, trigger=3950.0),
                    secs(T0, 30)).result
    sale = ex.place(req("s", "INFY", "SELL", "CNC", "LIMIT", 4, limit=1600.0),
                    secs(T0, 40)).result
    assert stop.status == sale.status == Status.OPEN
    bars = {"TCS": [bar("10:05", 4100, 4110, 4090, 4100)],
            "INFY": [bar("14:00", 1600, 1610, 1590, 1600)]}
    ex.catch_up_many({s: bars[s] for s in order}, GAP_START, GAP_END)
    assert ex.state.orders[stop.id].status == Status.CANCELLED
    assert ex.state.orders[stop.id].reject_reason == "Not enough free cash at the fill price"
    assert ex.state.orders[sale.id].status == Status.FILLED
    assert ex.state.holdings == {}


def test_catch_up_many_stops_first_across_symbols(setup, req):
    ex, w = setup(mis_qty=10)
    limit = ex.place(req("l1", "INFY", "BUY", "CNC", "LIMIT", 1, limit=1500.0),
                     secs(T0, 10)).result
    stop = ex.place(req("s1", "TCS", "SELL", "MIS", "SL-M", 10, trigger=3850.0),
                    secs(T0, 30)).result
    ch = ex.catch_up_many({"INFY": [bar("10:05", 1500, 1505, 1495, 1500)],
                           "TCS": [bar("10:05", 3840, 3845, 3835, 3842)]},
                          GAP_START, GAP_END)
    assert [f.order_id for f in ch.fills] == [stop.id, limit.id]


def test_catch_up_many_validates_everything_first(setup, req):
    ex, w = setup(mis_qty=10)
    before = copy.deepcopy(ex.state)
    good = [bar("15:10", 3880, 3890, 3870, 3885)]
    naive = [Bar(dt.datetime(2026, 12, 8, 15, 11), 3880, 3890, 3870, 3885, 1)]
    for bad in ({"TCS": good, "NOPE": good}, {"TCS": good, "INFY": naive}, [("TCS", good)]):
        with pytest.raises(ValueError):
            ex.catch_up_many(bad, GAP_START, GAP_END)
        assert ex.state == before
    with pytest.raises(ValueError):
        ex.catch_up(["TCS"], good, GAP_START, GAP_END)


def test_duplicate_minute_keeps_first_bar(setup, req):
    ex, w = setup(mis_qty=10)
    o = ex.place(req("s1", "TCS", "SELL", "MIS", "SL", 10, limit=3848.0, trigger=3850.0),
                 secs(T0, 30)).result
    bars = [bar("10:05", 3846, 3846, 3845, 3846), bar("10:05", 3849, 3849, 3840, 3845)]
    ch = ex.catch_up("TCS", bars, GAP_START, GAP_END)
    assert ch.fills == [] and ex.state.orders[o.id].triggered
    assert ch.notes == ["Skipped 1 candles"]
    assert ex.state.last_ticks["TCS"].ltp == 3846.0


def test_out_of_session_bars_counted(setup):
    ex, w = setup()
    ch = ex.catch_up("TCS", [bar("15:30", 3900, 3901, 3899, 3900),
                             bar("09:10", 3900, 3901, 3899, 3900, day=NEXT)],
                     GAP_START, ist(f"{NEXT} 10:00"))
    assert ch.notes == ["Skipped 2 candles"]


def test_slm_buy_gap_up_fills_at_open(setup, req):
    ex, w = setup()
    o = ex.place(req("b1", "TCS", "BUY", "CNC", "SL-M", 2, trigger=3950.0),
                 secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("10:05", 4000, 4010, 3990, 4005)], GAP_START, GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.price == buy_fill(4000, 0.05, 0.05)


def test_limit_sell_fills_at_limit_when_high_touches(setup, req):
    ex, w = setup(mis_qty=10)
    o = ex.place(req("t1", "TCS", "SELL", "MIS", "LIMIT", 10, limit=3950.0),
                 secs(T0, 30)).result
    ch = ex.catch_up("TCS", [bar("10:05", 3940, 3949.95, 3935, 3945)], GAP_START, GAP_END)
    assert ch.fills == []
    ch = ex.catch_up("TCS", [bar("10:06", 3940, 3955, 3935, 3945)], GAP_START, GAP_END)
    [f] = ch.fills
    assert f.order_id == o.id and f.price == 3950.0 and len(ch.trades) == 1


def test_is_stale_with_unhashable_symbol(setup):
    ex, w = setup()
    assert ex.is_stale(["TCS"], T0) is True


# ---- fix round 2 ---------------------------------------------------------------------------

def test_overlapping_calls_never_replay_seen_minutes(setup, req):
    bars = [bar("10:05", 3950, 3990, 3940, 3960), bar("10:30", 4020, 4025, 4015, 4020),
            bar("10:31", 4050, 4060, 4040, 4055), bar("10:40", 4050, 4060, 4040, 4055)]
    results = []
    for split in (False, True):
        ex, w = setup()
        o = ex.place(req("s", "TCS", "BUY", "CNC", "SL", 2, limit=4010.0, trigger=4000.0,
                         wallet=w), secs(T0, 10)).result
        if split:
            ex.catch_up_many({"TCS": bars[:3]}, GAP_START, ist(f"{DAY} 10:35"))
            assert ex.state.orders[o.id].triggered
        ch = ex.catch_up_many({"TCS": bars}, GAP_START, ist(f"{DAY} 11:00"))
        assert ch.fills == [] and not any(n.startswith("Skipped") for n in ch.notes)
        stored = ex.state.orders[o.id]
        results.append((stored.status, stored.triggered, ex.state.wallets[w].cash,
                        ex.state.last_ticks["TCS"]))
    assert results[0] == results[1]
    assert results[0][:2] == (Status.OPEN, True)


def test_same_gap_twice_gives_no_new_fills(setup, req):
    ex, w = setup(mis_qty=10)
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 2, limit=3890.0), secs(T0, 30))
    ex.place(req("s1", "TCS", "SELL", "MIS", "SL-M", 10, trigger=3850.0), secs(T0, 31))
    bars = {"TCS": [bar("10:05", 3895, 3900, 3885, 3890), bar("11:00", 3860, 3860, 3840, 3845)]}
    first = ex.catch_up_many(bars, GAP_START, GAP_END)
    assert len(first.fills) == 2
    before = copy.deepcopy(ex.state)
    again = ex.catch_up_many(bars, GAP_START, GAP_END)
    assert again == Changes() and ex.state == before


def test_sl_fills_in_trigger_minute_at_worse_of_trigger_and_open(setup, req):
    ex, w = setup(mis_qty=10)
    a = ex.place(req("s1", "TCS", "SELL", "MIS", "SL", 5, limit=3840.0, trigger=3850.0),
                 secs(T0, 30)).result
    b = ex.place(req("s2", "TCS", "SELL", "MIS", "SL", 5, limit=3840.0, trigger=3850.0),
                 secs(T0, 31)).result
    ch = ex.catch_up("TCS", [bar("10:05", 3860, 3860, 3835, 3838)], GAP_START, GAP_END)
    assert [(f.order_id, f.price) for f in ch.fills] == [(a.id, 3850.0), (b.id, 3850.0)]
    ex2, w2 = setup(mis_qty=10)
    c = ex2.place(req("s1", "TCS", "SELL", "MIS", "SL", 10, limit=3840.0, trigger=3850.0,
                      wallet=w2), secs(T0, 30)).result
    ch = ex2.catch_up("TCS", [bar("10:05", 3845, 3846, 3835, 3838)], GAP_START, GAP_END)
    assert [(f.order_id, f.price) for f in ch.fills] == [(c.id, 3845.0)]  # gap down to open


def test_sl_triggered_before_1510_fills_then_squared_off(setup, req):
    ex, w = setup()  # repro t7r/sl.py: live trading fills it, so catch-up must too
    o = ex.place(req("s", "TCS", "BUY", "MIS", "SL", 10, limit=3960.0, trigger=3950.0),
                 secs(T0, 10)).result
    bars = [bar("15:05", 3900, 3955, 3900, 3950), bar("15:10", 3800, 3805, 3790, 3800)]
    ch = ex.catch_up_many({"TCS": bars}, GAP_START, GAP_END)
    assert [f.price for f in ch.fills] == [3950.0, sell_fill(3800, 0.05, 0.05)]
    assert ch.fills[0].order_id == o.id and ex.state.orders[o.id].status == Status.FILLED
    assert ex.state.orders[ch.fills[1].order_id].square_off
    assert (w, "TCS") not in ex.state.positions


def test_crossing_close_runs_full_day_close(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0),
                 secs(T0, 30)).result
    i = ex.place(req("c2", "INFY", "BUY", "CNC", "SL-M", 1, trigger=1550.0),
                 secs(T0, 31)).result
    assert ex.state.wallets[w].blocked_cash > 0
    with pytest.raises(ValueError, match="INFY"):  # INFY has an OPEN order on the day
        ex.catch_up_many({"TCS": [bar("14:00", 3880, 3885, 3875, 3880)]}, GAP_START,
                         ist(f"{DAY} 15:40"))
    ch = ex.catch_up_many({"TCS": [bar("14:00", 3880, 3885, 3875, 3880)], "INFY": []},
                          GAP_START, ist(f"{DAY} 15:40"))
    for order in (o, i):
        stored = ex.state.orders[order.id]
        assert stored.status == Status.CANCELLED and stored.reject_reason == "Day ended"
        assert stored in ch.orders and stored.updated_at == ist(f"{DAY} 15:30")
    assert ex.state.wallets[w].blocked_cash == 0
    assert DAY in ex.state.squared_off_days and DAY in ex.state.closed_days
    assert ex.state.latest_day == DAY


# ---- fix round 3 ---------------------------------------------------------------------------

def test_partly_seen_first_minute_not_replayed(setup, req):
    ex, w = setup()  # repro t7r/rep_mid.py
    ex.place(req("b", "INFY", "BUY", "CNC", "MARKET", 10, wallet=w), secs(T0, 5))
    ex.on_tick(PriceTick("INFY", 1500.0, secs(T0, 10)))
    o = ex.place(req("s", "INFY", "SELL", "CNC", "SL", 10, limit=1485.0, trigger=1490.0,
                     wallet=w), secs(T0, 20)).result
    ex.on_tick(PriceTick("INFY", 1500.0, ist(f"{DAY} 10:05")))
    ex.on_tick(PriceTick("INFY", 1480.0, secs(ist(f"{DAY} 10:05"), 20)))  # triggers live
    assert ex.state.orders[o.id].triggered
    bars = [bar("10:05", 1500, 1500, 1470, 1475), bar("10:06", 1474, 1476, 1460, 1462),
            bar("10:07", 1460, 1461, 1440, 1445)]
    ch = ex.catch_up_many({"INFY": bars}, ist(f"{DAY} 10:05"), ist(f"{DAY} 10:30"))
    assert ch.fills == [] and ex.state.orders[o.id].status == Status.OPEN
    assert ex.state.last_ticks["INFY"] == PriceTick("INFY", 1445.0, ist(f"{DAY} 10:08"))


def test_minute_still_forming_at_gap_end_left_to_live_feed(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0), T0)
    bars = [bar("10:04", 3900, 3901, 3899, 3900), bar("10:05", 3890, 3890, 3880, 3885)]
    before = copy.deepcopy(ex.state)
    with pytest.raises(ValueError, match="whole minute"):
        ex.catch_up_many({"TCS": bars}, GAP_START, secs(ist(f"{DAY} 10:05"), 30))
    assert ex.state == before
    ch = ex.catch_up_many({"TCS": bars}, GAP_START, ist(f"{DAY} 10:05"))
    assert ch.fills == [] and ex.state.last_ticks["TCS"].at == ist(f"{DAY} 10:05")
    ch = ex.on_tick(PriceTick("TCS", 3885.0, secs(ist(f"{DAY} 10:05"), 10)))
    assert ch.fills[0].source == "live"


def test_gap_end_must_be_whole_minute(setup):
    ex, w = setup(mis_qty=10)
    before = copy.deepcopy(ex.state)
    bars = [bar("10:05", 3900, 3901, 3899, 3900)]
    for end in (secs(ist(f"{DAY} 10:30"), 1), ist(f"{DAY} 10:30") + dt.timedelta(microseconds=1),
                ist(f"{DAY} 10:30").astimezone(dt.timezone.utc) + dt.timedelta(seconds=5)):
        with pytest.raises(ValueError, match="whole minute"):
            ex.catch_up_many({"TCS": bars}, GAP_START, end)
        with pytest.raises(ValueError, match="whole minute"):
            ex.catch_up("TCS", bars, GAP_START, end)
        assert ex.state == before
    ex.catch_up_many({"TCS": bars}, GAP_START, ist(f"{DAY} 10:30").astimezone(dt.timezone.utc))


def test_sl_opening_beyond_limit_fills_at_limit_when_minute_returns(setup, req):
    ex, w = setup()  # repro t7r/rep_sl.py
    ex.on_tick(PriceTick("INFY", 1500.0, ist(f"{DAY} 14:27")))
    o = ex.place(req("c0", "INFY", "BUY", "CNC", "SL", 5, limit=1530.5, trigger=1526.5),
                 secs(ist(f"{DAY} 14:27"), 40)).result
    ch = ex.catch_up_many({"INFY": [bar("14:28", 1534.10, 1541.80, 1527.65, 1528.80)]},
                          ist(f"{DAY} 14:28"), ist(f"{DAY} 15:00"))
    [f] = ch.fills
    assert f.order_id == o.id and f.price == 1530.5
    # opened beyond the limit and never came back: only triggers
    ex2, w2 = setup()
    ex2.on_tick(PriceTick("INFY", 1500.0, ist(f"{DAY} 14:27")))
    o2 = ex2.place(req("c0", "INFY", "BUY", "CNC", "SL", 5, limit=1530.5, trigger=1526.5,
                       wallet=w2), secs(ist(f"{DAY} 14:27"), 40)).result
    ch = ex2.catch_up_many({"INFY": [bar("14:28", 1534.10, 1541.80, 1531.0, 1535.0)]},
                           ist(f"{DAY} 14:28"), ist(f"{DAY} 15:00"))
    assert ch.fills == [] and ex2.state.orders[o2.id].triggered


def test_live_queued_squareoff_is_reused_not_duplicated(setup):
    ex, w = setup(mis_qty=10)
    queued = ist(f"{DAY} 15:10") + dt.timedelta(seconds=30)
    ex.on_time(queued)  # the feed was down: the square-off waits for a price
    [sq] = [o for o in ex.state.orders.values() if o.square_off]
    bars = [bar("15:10", 3910, 3915, 3905, 3912), bar("15:11", 3920, 3925, 3915, 3920)]
    ch = ex.catch_up_many({"TCS": bars}, GAP_START, GAP_END)
    assert [o.id for o in ex.state.orders.values() if o.square_off] == [sq.id]
    [f] = ch.fills
    assert f.order_id == sq.id and f.at == ist(f"{DAY} 15:11")
    assert f.price == sell_fill(3920, 0.05, 0.05)


def test_missing_symbol_on_a_closed_day_raises(setup, req):
    ex, w = setup(mis_qty=10)  # TCS has an MIS lot on DAY
    before = copy.deepcopy(ex.state)
    bars = [bar("11:00", 1500, 1500, 1500, 1500)]
    with pytest.raises(ValueError, match="TCS"):
        ex.catch_up_many({"INFY": bars}, GAP_START, ist(f"{NEXT} 09:20"))
    with pytest.raises(ValueError, match="TCS"):
        ex.catch_up("INFY", bars, GAP_START, ist(f"{NEXT} 09:20"))
    assert ex.state == before
    ch = ex.catch_up_many({"INFY": bars, "TCS": []}, GAP_START, ist(f"{NEXT} 09:20"))
    [f] = ch.fills
    assert f.price == sell_fill(3900, 0.05, 0.05) and LAST_PRICE in ch.notes


def test_overlapping_calls_match_single_call_day_sets(setup):
    bars = [bar("11:00", 3900, 3901, 3899, 3900), bar("10:00", 3910, 3911, 3909, 3910, day=NEXT)]
    out = []
    for cuts in ([ist(f"{NEXT} 11:00")], [ist(f"{DAY} 12:00"), ist(f"{NEXT} 09:30"),
                                          ist(f"{NEXT} 11:00")]):
        ex, w = setup()
        for end in cuts:
            ex.catch_up_many({"TCS": bars}, GAP_START, end)
        out.append((ex.state.squared_off_days, ex.state.closed_days, ex.state.latest_day,
                    ex.state.last_ticks["TCS"]))
    assert out[0] == out[1]
    assert out[0][1] == {DAY} and out[0][2] == NEXT


def test_mid_minute_split_replays_the_cut_minute_once(setup, req):
    bars = [bar("10:04", 3900, 3901, 3899, 3900), bar("10:05", 3895, 3895, 3885, 3890)]
    fills = []
    for cuts in ([(GAP_START, ist(f"{DAY} 10:30"))],
                 [(GAP_START, ist(f"{DAY} 10:05")),
                  (secs(ist(f"{DAY} 10:05"), 11), ist(f"{DAY} 10:30"))]):
        ex, w = setup()
        ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3890.0, wallet=w), T0)
        got = []
        for a, b in cuts:
            got += [(f.price, f.at) for f in ex.catch_up_many({"TCS": bars}, a, b).fills]
        fills.append(got)
    assert fills[0] == fills[1] == [(3890.0, ist(f"{DAY} 10:05"))]


# ---- candles must start on a whole minute --------------------------------------------------

def test_off_minute_candle_is_skipped_and_counted(config, clock, ids, req):
    """probe_time P3: a 10:00:45 candle used to fill an order placed at 10:00:40 and push the
    last tick to 10:01:45, so the real 10:01 candle was dropped."""
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 1_000_000, ist(f"{DAY} 09:00"))
    ex.on_tick(PriceTick("TCS", 100.0, T0))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 1), secs(T0, 40)).result
    bars = [Bar(secs(T0, 45), 100, 100, 100, 100, 1),
            Bar(secs(T0, 60), 101, 101, 101, 101, 1),
            Bar(ist(f"{DAY} 10:02") + dt.timedelta(microseconds=1), 102, 102, 102, 102, 1)]
    ch = ex.catch_up_many({"TCS": bars}, secs(T0, 30), ist(f"{DAY} 10:05"))
    assert [(f.order_id, f.at, f.price) for f in ch.fills] == [
        (o.id, secs(T0, 60), buy_fill(101.0, 0.05, 0.05))]
    assert ch.notes == [NOTE, "Skipped 2 candles"]
    assert ex.state.last_ticks["TCS"].at == ist(f"{DAY} 10:02")


def test_off_minute_candle_outside_the_window_is_ignored_not_counted(setup):
    ex, _ = setup()
    late = Bar(ist(f"{DAY} 10:10") + dt.timedelta(seconds=5), 3900, 3900, 3900, 3900, 1)
    ch = ex.catch_up("TCS", [late], GAP_START, ist(f"{DAY} 10:10"))
    assert ch == Changes()
