"""Host operations: retire_wallet, remove_user, apply_split, and the trade's entry fields
(opened_at, buy_fill_id)."""
import copy
import datetime as dt

import pytest

from backend.exchange import (
    Exchange, Holding, Lot, OrderRequest, OrderType, Position, PriceTick, Product, Side,
    Status, state_from_dict, state_to_dict,
)
from tests.helpers import ist

DAY = "2026-12-08"
T0 = ist(f"{DAY} 10:00")
AFTER = ist(f"{DAY} 16:00")


def at(seconds: int) -> dt.datetime:
    return T0 + dt.timedelta(seconds=seconds)


def order(user, wallet, cid, side, product, qty, type="MARKET", limit=None, symbol="TCS"):
    return OrderRequest(user, wallet, cid, symbol, Side(side), Product(product),
                        OrderType(type), qty, limit)


def tick(ex, ltp, seconds, symbol="TCS"):
    return ex.on_tick(PriceTick(symbol, ltp, at(seconds)))


@pytest.fixture
def ex(config, clock, ids):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 1_000_000, ist(f"{DAY} 09:00"))  # w1
    ex.open_wallet("u2", 1_000_000, ist(f"{DAY} 09:00"))  # w2
    tick(ex, 100.0, 0)
    return ex


def fill(ex, user, wallet, cid, side, product, qty, seconds, ltp=100.0):
    """Place a MARKET order at `seconds` and fill it with a tick one second later."""
    o = ex.place(order(user, wallet, cid, side, product, qty), at(seconds)).result
    assert o.status == Status.OPEN, o.reject_reason
    ch = tick(ex, ltp, seconds + 1)
    assert ex.state.orders[o.id].status == Status.FILLED
    return ch


def snapshot(ex):
    return copy.deepcopy(state_to_dict(ex.state))


# ---- retire_wallet ------------------------------------------------------------------------

def test_retire_wallet_removes_wallet_and_finished_orders(ex):
    fill(ex, "u1", "w1", "b", "BUY", "CNC", 5, 2)
    fill(ex, "u1", "w1", "s", "SELL", "CNC", 5, 4)
    ex.place(order("u1", "w1", "r", "BUY", "CNC", 1, symbol="XYZ"), at(6))  # rejected
    assert [o for o in ex.state.orders.values() if o.wallet_id == "w1"]
    assert ex.retire_wallet("w1") is None
    assert "w1" not in ex.state.wallets
    assert not [o for o in ex.state.orders.values() if o.wallet_id == "w1"]
    assert "w2" in ex.state.wallets
    state_from_dict(state_to_dict(ex.state))  # still loads


@pytest.mark.parametrize("held", ["open_order", "position", "holding"])
def test_retire_wallet_refused_while_active(ex, held):
    if held == "open_order":
        ex.place(order("u1", "w1", "l", "BUY", "CNC", 1, "LIMIT", limit=90.0), at(2))
    else:
        fill(ex, "u1", "w1", "b", "BUY", "MIS" if held == "position" else "CNC", 3, 2)
    before = snapshot(ex)
    assert ex.retire_wallet("w1") == "Close open orders and positions first"
    assert before == state_to_dict(ex.state)


def test_retire_unknown_wallet_raises(ex):
    pytest.raises(ValueError, ex.retire_wallet, "nope")
    pytest.raises(ValueError, ex.retire_wallet, ["w1"])


# ---- remove_user --------------------------------------------------------------------------

def test_remove_user_removes_only_that_user(ex):
    fill(ex, "u1", "w1", "b1", "BUY", "MIS", 2, 2)
    fill(ex, "u1", "w1", "b2", "BUY", "CNC", 3, 4)
    ex.place(order("u1", "w1", "l", "BUY", "CNC", 1, "LIMIT", limit=90.0), at(6))
    fill(ex, "u2", "w2", "b3", "BUY", "CNC", 1, 8)
    seq, days = ex.state.order_seq, (set(ex.state.closed_days), ex.state.latest_day)
    ticks = dict(ex.state.last_ticks)
    assert ex.remove_user("u1") == 1
    assert {w.user_id for w in ex.state.wallets.values()} == {"u2"}
    assert ex.state.orders and all(o.user_id == "u2" for o in ex.state.orders.values())
    assert not ex.state.positions and list(ex.state.holdings) == [("w2", "TCS")]
    assert ex.state.order_seq == seq and ex.state.last_ticks == ticks
    assert (ex.state.closed_days, ex.state.latest_day) == days
    state_from_dict(state_to_dict(ex.state))


def test_remove_user_also_drops_foreign_orders_on_their_wallet(ex):
    o = ex.place(order("u2", "w1", "x", "BUY", "CNC", 1), at(2)).result
    assert o.status == Status.REJECTED and o.reject_reason == "Not your wallet"
    mine = ex.place(order("u1", "w2", "y", "BUY", "CNC", 1), at(3)).result  # u1 on w2
    assert mine.reject_reason == "Not your wallet"
    assert ex.remove_user("u1") == 1
    assert o.id not in ex.state.orders and mine.id not in ex.state.orders
    state_from_dict(state_to_dict(ex.state))


def test_remove_unknown_user_removes_nothing(ex):
    before = snapshot(ex)
    assert ex.remove_user("nobody") == 0
    assert before == state_to_dict(ex.state)


# ---- apply_split --------------------------------------------------------------------------

def hold(ex, wallet, user, qtys, price=100.0, charges=1.2, symbol="TCS"):
    ex.state.holdings[(wallet, symbol)] = Holding(
        wallet, user, symbol, [Lot(q, price, charges, T0, f"f-{wallet}-{i}")
                               for i, q in enumerate(qtys)])


def test_split_two_for_one(ex):
    hold(ex, "w1", "u1", [10])
    ch = ex.apply_split("TCS", 2, 1, AFTER)
    lot = ex.state.holdings[("w1", "TCS")].lots[0]
    assert (lot.qty, lot.price, lot.charges, lot.at) == (20, 50.0, 1.2, T0)
    assert lot.buy_fill_id == "f-w1-0"
    assert ch.holdings == [ex.state.holdings[("w1", "TCS")]]
    assert ch.result is None and ch.notes == ["Applied 2:1 to TCS for 1 holdings"]


def test_split_every_lot_of_every_holding(ex):
    hold(ex, "w1", "u1", [2, 4], price=99.0)
    hold(ex, "w2", "u2", [6])
    hold(ex, "w2", "u2", [7], symbol="INFY")
    ch = ex.apply_split("TCS", 3, 2, AFTER)
    assert [(lot.qty, lot.price) for lot in ex.state.holdings[("w1", "TCS")].lots] == \
        [(3, 66.0), (6, 66.0)]
    assert [lot.qty for lot in ex.state.holdings[("w2", "TCS")].lots] == [9]
    assert [lot.qty for lot in ex.state.holdings[("w2", "INFY")].lots] == [7]
    assert len(ch.holdings) == 2 and ch.notes == ["Applied 3:2 to TCS for 2 holdings"]


def test_split_scales_last_tick(ex):
    tick(ex, 100.10, 2)
    hold(ex, "w1", "u1", [10])
    ex.apply_split("TCS", 2, 1, AFTER)
    assert ex.state.last_ticks["TCS"].ltp == 50.05
    assert ex.state.last_ticks["TCS"].at == at(2)


def test_split_does_not_advance_mark_or_close_days(ex):
    hold(ex, "w1", "u1", [10])
    later = ist("2026-12-09 08:00")
    days = (set(ex.state.closed_days), set(ex.state.squared_off_days), ex.state.latest_day)
    ex.apply_split("TCS", 2, 1, later)
    ex.retire_wallet("w2")
    ex.remove_user("u2")
    assert (ex.state.closed_days, ex.state.squared_off_days, ex.state.latest_day) == days


@pytest.mark.parametrize("case,note", [
    ("past_date", "The exchange has moved past that date"),
    ("market_open", "Market is open"),
    ("open_order", "Close open orders in TCS first"),
    ("mis_position", "Intraday positions in TCS are still open"),
    ("part_shares", "This ratio would leave part shares"),     # one lot of 3 shares, ratio 3:2
    ("part_lots", "This ratio would leave part shares"),       # lots [1, 1], ratio 3:2
    ("too_large", "This ratio would make a holding too large"),  # lot of 2,000,000, ratio 10:1
])
def test_split_refused(ex, case, note):
    now, num, den = AFTER, 3, 2
    hold(ex, "w1", "u1", [4])
    if case == "past_date":
        ex.on_time(ist("2026-12-09 09:00"))
    elif case == "market_open":
        now = at(5)
    elif case == "open_order":
        ex.place(order("u2", "w2", "l", "BUY", "MIS", 1, "LIMIT", limit=90.0), at(2))
    elif case == "mis_position":
        ex.state.positions[("w2", "TCS")] = Position("w2", "u2", "TCS",
                                                     [Lot(2, 100.0, 1.0, T0, "f9")])
    elif case == "part_shares":
        hold(ex, "w2", "u2", [3])
    elif case == "part_lots":
        hold(ex, "w2", "u2", [1, 1])
    elif case == "too_large":
        hold(ex, "w2", "u2", [2_000_000])
        num, den = 10, 1
    before = snapshot(ex)
    ch = ex.apply_split("TCS", num, den, now)
    assert ch.notes == [note] and ch.result is None and not ch.holdings
    assert before == state_to_dict(ex.state)


def test_state_loads_after_split(ex):
    fill(ex, "u1", "w1", "b", "BUY", "CNC", 10, 2)
    ex.apply_split("TCS", 5, 2, AFTER)
    restored = state_from_dict(state_to_dict(ex.state))
    assert state_to_dict(restored) == state_to_dict(ex.state)
    assert restored.holdings[("w1", "TCS")].lots[0].qty == 25


def test_split_bad_args_raise(ex):
    for args in (("XYZ", 2, 1), ("TCS", 0, 1), ("TCS", 2, 2), ("TCS", 2.0, 1),
                 ("TCS", 1001, 1), ("TCS", True, 1), ("TCS", 1, 0), ("TCS", 1, 1001),
                 ("TCS", 1, False), (["TCS"], 2, 1)):
        with pytest.raises(ValueError):
            ex.apply_split(*args, AFTER)
    hold(ex, "w1", "u1", [10])
    assert ex.apply_split("TCS", 1, 1000, AFTER).notes == ["This ratio would leave part shares"]


# ---- trade entry fields -------------------------------------------------------------------

def test_trade_has_opened_at_and_buy_fill_id(ex):
    buy = fill(ex, "u1", "w1", "b", "BUY", "CNC", 5, 2).fills[0]
    lot = ex.state.holdings[("w1", "TCS")].lots[0]
    assert lot.buy_fill_id == buy.id and lot.at == buy.at
    trade = fill(ex, "u1", "w1", "s", "SELL", "CNC", 5, 4).trades[0]
    assert trade.opened_at == buy.at and trade.buy_fill_id == buy.id
    assert trade.closed_at == at(5)


def test_sell_across_lots_keeps_each_lots_entry(ex):
    b1 = fill(ex, "u1", "w1", "b1", "BUY", "CNC", 2, 2).fills[0]
    b2 = fill(ex, "u1", "w1", "b2", "BUY", "CNC", 3, 4).fills[0]
    trades = fill(ex, "u1", "w1", "s", "SELL", "CNC", 4, 6).trades
    assert [(t.qty, t.buy_fill_id, t.opened_at) for t in trades] == \
        [(2, b1.id, b1.at), (2, b2.id, b2.at)]
    assert ex.state.holdings[("w1", "TCS")].lots[0].buy_fill_id == b2.id


def test_buy_fill_id_round_trips(ex):
    buy = fill(ex, "u1", "w1", "b", "BUY", "MIS", 5, 2).fills[0]
    d = state_to_dict(ex.state)
    assert d["positions"][0]["lots"][0]["buy_fill_id"] == buy.id
    restored = state_from_dict(d)
    assert restored.positions[("w1", "TCS")].lots[0].buy_fill_id == buy.id


def test_lot_without_buy_fill_id_loads_as_empty(ex):
    fill(ex, "u1", "w1", "b", "BUY", "CNC", 5, 2)
    d = state_to_dict(ex.state)
    del d["holdings"][0]["lots"][0]["buy_fill_id"]
    assert state_from_dict(d).holdings[("w1", "TCS")].lots[0].buy_fill_id == ""
