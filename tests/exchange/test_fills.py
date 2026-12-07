import datetime as dt

import pytest

from backend.exchange.charges import DELIVERY, INTRADAY, leg_charges
from backend.exchange.exchange import Exchange
from backend.exchange.models import Changes, PriceTick, Side, Status
from backend.exchange.rules import buy_fill, sell_fill
from tests.exchange.conftest import ist

T0 = ist("2026-12-08 10:00")


def at(seconds: int) -> dt.datetime:
    return T0 + dt.timedelta(seconds=seconds)


@pytest.fixture
def setup(config, clock, ids):
    def make(cash=100000, symbol="TCS", ltp=3900.0):
        ex = Exchange(config, clock, ids)
        w = ex.open_wallet("u1", cash, ist("2026-12-08 09:00")).wallets[0].id
        ex.state.last_ticks[symbol] = PriceTick(symbol, ltp, T0)
        return ex, w
    return make


def tick(ex, ltp, seconds, symbol="TCS"):
    return ex.on_tick(PriceTick(symbol, ltp, at(seconds)))


def test_market_ignores_tick_at_same_instant(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0).orders[0]
    tick(ex, 3900.0, 0)
    assert ex.state.orders[o.id].status == Status.OPEN
    ch = tick(ex, 3900.0, 2)
    o = ex.state.orders[o.id]
    assert o.status == Status.FILLED
    assert o.updated_at == at(2)
    assert ch.fills[0].price == buy_fill(3900.0, 0.05, 0.05) == 3901.95
    assert ch.fills[0].source == "live"
    assert ch.fills[0].order_id == o.id


def test_market_buy_then_market_sell_round_trip(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
    ch = tick(ex, 3900.0, 2)
    assert ch.fills[0].price == 3901.95
    ex.place(req("c2", "TCS", "SELL", "MIS", "MARKET", 10), at(5))
    ch = tick(ex, 3920.0, 10)
    assert ch.fills[0].price == 3918.0
    buy_total = leg_charges(Side.BUY, 10, 3901.95, INTRADAY)["total"]
    sell_total = leg_charges(Side.SELL, 10, 3918.0, INTRADAY)["total"]
    assert len(ch.trades) == 1
    t = ch.trades[0]
    assert t.qty == 10 and t.buy_price == 3901.95 and t.sell_price == 3918.0
    assert t.gross == round(10 * (3918.0 - 3901.95), 2) == 160.5
    assert t.buy_charges == buy_total and t.sell_charges == sell_total
    assert t.net == round(t.gross - t.buy_charges - t.sell_charges, 2)
    assert t.sell_fill_id == ch.fills[0].id
    wallet = ex.state.wallets[w]
    assert wallet.cash == round(100000 - 39019.5 - buy_total + 39180.0 - sell_total, 2)
    assert wallet.blocked_cash == 0
    assert (w, "TCS") not in ex.state.positions


def test_limit_buy_fills_at_better_price(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), T0).orders[0]
    tick(ex, 3895.0, 1)
    assert ex.state.orders[o.id].status == Status.OPEN
    ch = tick(ex, 3885.0, 2)
    assert ex.state.orders[o.id].status == Status.FILLED
    assert ch.fills[0].price == 3885.0
    charges = leg_charges(Side.BUY, 10, 3885.0, INTRADAY)["total"]
    assert ex.state.wallets[w].cash == round(100000 - 38850 - charges, 2)
    assert ex.state.wallets[w].blocked_cash == 0
    lot = ex.state.positions[(w, "TCS")].lots[0]
    assert (lot.qty, lot.price, lot.charges) == (10, 3885.0, charges)


def test_slm_sell_triggers_and_fills_with_slippage(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
    tick(ex, 3900.0, 2)
    o = ex.place(req("c2", "TCS", "SELL", "MIS", "SL-M", 10, trigger=3850.0), at(3)).orders[0]
    tick(ex, 3851.0, 4)
    assert ex.state.orders[o.id].status == Status.OPEN
    ch = tick(ex, 3849.0, 5)
    assert ex.state.orders[o.id].status == Status.FILLED
    assert ch.fills[0].price == sell_fill(3849.0, 0.05, 0.05) == 3847.05


def test_sl_becomes_limit(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
    tick(ex, 3900.0, 2)
    o = ex.place(req("c2", "TCS", "SELL", "MIS", "SL", 10, limit=3845.0, trigger=3850.0), at(3)).orders[0]
    ch = tick(ex, 3849.0, 4)
    o = ex.state.orders[o.id]
    assert o.triggered is True
    assert o.status == Status.FILLED
    assert ch.fills[0].price == 3849.0


def test_sl_triggered_but_below_limit_stays_open_and_triggered(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
    tick(ex, 3900.0, 2)
    o = ex.place(req("c2", "TCS", "SELL", "MIS", "SL", 10, limit=3845.0, trigger=3850.0), at(3)).orders[0]
    ch = tick(ex, 3840.0, 4)
    assert ex.state.orders[o.id].triggered is True
    assert ex.state.orders[o.id].status == Status.OPEN
    assert ch.orders[0].id == o.id and ch.fills == []
    ch = tick(ex, 3846.0, 5)  # back above the limit; already triggered, so it fills
    assert ex.state.orders[o.id].status == Status.FILLED
    assert ch.fills[0].price == 3846.0


def test_market_buy_gap_beyond_buffer_cancels(setup, req):
    blocked = round(10 * 1010.0 + leg_charges(Side.BUY, 10, 1010.0, INTRADAY)["total"], 2)
    ex, w = setup(cash=blocked, symbol="HAL", ltp=1000.0)
    o = ex.place(req("c1", "HAL", "BUY", "MIS", "MARKET", 10), T0).orders[0]
    assert o.status == Status.OPEN and o.blocked_cash == blocked
    ch = tick(ex, 1100.0, 2, symbol="HAL")
    o = ex.state.orders[o.id]
    assert o.status == Status.CANCELLED
    assert o.reject_reason == "Not enough free cash at the fill price"
    assert o.blocked_cash == 0
    assert o.updated_at == at(2)
    assert ex.state.wallets[w].cash == blocked
    assert ex.state.wallets[w].blocked_cash == 0
    assert ch.fills == [] and (w, "HAL") not in ex.state.positions


def test_fifo_two_lots_one_sell(setup, req):
    ex, w = setup(symbol="HAL", ltp=100.0)
    ex.place(req("c1", "HAL", "BUY", "MIS", "LIMIT", 5, limit=100.0), T0)
    tick(ex, 100.0, 1, symbol="HAL")
    tick(ex, 110.0, 2, symbol="HAL")
    ex.place(req("c2", "HAL", "BUY", "MIS", "LIMIT", 5, limit=110.0), at(2))
    tick(ex, 110.0, 3, symbol="HAL")
    pos = ex.state.positions[(w, "HAL")]
    c1 = leg_charges(Side.BUY, 5, 100.0, INTRADAY)["total"]
    c2 = leg_charges(Side.BUY, 5, 110.0, INTRADAY)["total"]
    assert [(l.qty, l.price, l.charges) for l in pos.lots] == [(5, 100.0, c1), (5, 110.0, c2)]
    tick(ex, 120.0, 4, symbol="HAL")
    ex.place(req("c3", "HAL", "SELL", "MIS", "LIMIT", 7, limit=120.0), at(4))
    ch = tick(ex, 120.0, 5, symbol="HAL")
    sell_total = leg_charges(Side.SELL, 7, 120.0, INTRADAY)["total"]
    assert [(t.qty, t.buy_price) for t in ch.trades] == [(5, 100.0), (2, 110.0)]
    t1, t2 = ch.trades
    assert t1.buy_charges == c1
    assert t2.buy_charges == round(c2 * 2 / 5, 2)
    assert t1.sell_charges == round(sell_total * 5 / 7, 2)
    assert round(t1.sell_charges + t2.sell_charges, 2) == sell_total
    assert t1.gross == 100.0 and t2.gross == 20.0
    for t in ch.trades:
        assert t.net == round(t.gross - t.buy_charges - t.sell_charges, 2)
    pos = ex.state.positions[(w, "HAL")]
    assert [(l.qty, l.price) for l in pos.lots] == [(3, 110.0)]
    assert pos.lots[0].charges == round(c2 - t2.buy_charges, 2)


def test_cnc_buy_goes_to_holdings(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 10), T0)
    ch = tick(ex, 3900.0, 2)
    assert ex.state.holdings[(w, "TCS")].qty == 10
    assert (w, "TCS") not in ex.state.positions
    assert ch.holdings[0].qty == 10 and ch.positions == []
    charges = leg_charges(Side.BUY, 10, 3901.95, DELIVERY)["total"]
    assert ex.state.wallets[w].cash == round(100000 - 39019.5 - charges, 2)
    assert ch.fills[0].charges == leg_charges(Side.BUY, 10, 3901.95, DELIVERY)


def test_sell_fill_with_no_shares_is_cancelled(setup, req):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 10), T0)
    tick(ex, 3900.0, 2)
    o = ex.place(req("c2", "TCS", "SELL", "MIS", "LIMIT", 10, limit=3950.0), at(3)).orders[0]
    del ex.state.positions[(w, "TCS")]
    cash = ex.state.wallets[w].cash
    ch = tick(ex, 3950.0, 4)
    o = ex.state.orders[o.id]
    assert o.status == Status.CANCELLED
    assert o.reject_reason == "No shares left to sell"
    assert ch.fills == [] and ch.trades == []
    assert ex.state.wallets[w].cash == cash


def test_tick_outside_universe_changes_nothing(setup, req):
    ex, w = setup()
    ch = ex.on_tick(PriceTick("XYZ", 100.0, at(1)))
    assert ch == Changes()
    assert "XYZ" not in ex.state.last_ticks


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0, -5.0, True, "3900"])
def test_bad_ltp_is_ignored(setup, req, bad):
    ex, w = setup()
    ex.place(req("c1", "TCS", "BUY", "MIS", "MARKET", 1), T0)
    ch = ex.on_tick(PriceTick("TCS", bad, at(2)))
    assert ch == Changes()
    assert ex.state.last_ticks["TCS"].at == T0


def test_older_tick_is_ignored(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), T0).orders[0]
    tick(ex, 3900.0, 5)
    ch = tick(ex, 3800.0, 2)
    assert ch == Changes()
    assert ex.state.last_ticks["TCS"].at == at(5)
    assert ex.state.last_ticks["TCS"].ltp == 3900.0
    assert ex.state.orders[o.id].status == Status.OPEN


def test_tick_while_market_closed_fills_nothing(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), T0).orders[0]
    closed = ist("2026-12-08 15:30")
    ch = ex.on_tick(PriceTick("TCS", 3800.0, closed))
    assert ch.fills == []
    assert ex.state.orders[o.id].status == Status.OPEN
    assert ex.state.last_ticks["TCS"].at == closed


def test_naive_tick_time_raises_and_aware_is_converted(setup, req):
    ex, w = setup()
    with pytest.raises(ValueError):
        ex.on_tick(PriceTick("TCS", 3900.0, dt.datetime(2026, 12, 8, 10, 0, 5)))
    utc = at(5).astimezone(dt.timezone.utc)
    ex.on_tick(PriceTick("TCS", 3900.0, utc))
    stored = ex.state.last_ticks["TCS"].at
    assert stored == at(5) and stored.utcoffset() == T0.utcoffset()


def test_orders_checked_in_placed_order(setup, req):
    ex, w = setup()
    a = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), T0).orders[0]
    tick(ex, 3900.0, 1)
    b = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), at(1)).orders[0]
    ch = tick(ex, 3880.0, 2)
    assert [f.order_id for f in ch.fills] == [a.id, b.id]
    assert ex.state.positions[(w, "TCS")].qty == 2
