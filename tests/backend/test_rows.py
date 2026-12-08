import dataclasses
from datetime import date, datetime
from enum import Enum

import pytest

from backend.db.rows import RowSet, rows_from_changes
from backend.exchange import Changes, Exchange, PriceTick
from backend.exchange.models import (
    ExchangeConfig, Order, OrderRequest, OrderType, Product, Side, Status,
)
from engine.calendar import SessionClock, load_holidays
from tests.helpers import ist

T0 = ist("2026-12-08 10:00")
PLAIN = (str, int, float, bool, type(None), dict, list, datetime, date)


@pytest.fixture
def ex():
    n: dict[str, int] = {}

    def new_id(prefix):
        n[prefix] = n.get(prefix, 0) + 1
        return f"{prefix}{n[prefix]}"

    e = Exchange(ExchangeConfig(frozenset({"TCS"})), SessionClock(load_holidays()), new_id)
    e.open_wallet("u1", 100000, ist("2026-12-08 09:00"))
    e.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, T0)
    return e


def order(ex, side, qty=10, cid="c1", product=Product.MIS, sec=0):
    return ex.place(OrderRequest("u1", "w1", cid, "TCS", side, product, OrderType.MARKET, qty),
                    T0.replace(second=sec))


def tick(ex, price, sec):
    return ex.on_tick(PriceTick("TCS", price, T0.replace(second=sec)))


def bought(ex):
    return order(ex, Side.BUY).merge(tick(ex, 3900.0, 5))


def sold_out(ex):
    ch = bought(ex)
    return ch.merge(order(ex, Side.SELL, cid="c2", sec=10)).merge(tick(ex, 3910.0, 15))


def all_values(rs: RowSet):
    for rows in (rs.orders, rs.fills, rs.wallets, rs.trades, rs.positions_upsert,
                 rs.holdings_upsert):
        for row in rows:
            yield from row.values()


def test_emptied_position_is_deleted(ex):
    rs = rows_from_changes(sold_out(ex), ex.state)
    assert rs.positions_delete == [("w1", "TCS")]
    assert rs.positions_upsert == [] and rs.holdings_delete == []


def test_open_position_upserts_from_state(ex):
    rs = rows_from_changes(bought(ex), ex.state)
    assert rs.positions_delete == []
    assert rs.positions_upsert == [{
        "wallet_id": "w1", "user_id": "u1", "symbol": "TCS", "qty": 10,
        "avg_price": round(ex.state.positions[("w1", "TCS")].avg_price, 4)}]


def test_holding_rows(ex):
    ch = order(ex, Side.BUY, product=Product.CNC).merge(tick(ex, 3900.0, 5))
    rs = rows_from_changes(ch, ex.state)
    assert [r["qty"] for r in rs.holdings_upsert] == [10] and rs.positions_upsert == []
    del ex.state.holdings[("w1", "TCS")]
    assert rows_from_changes(ch, ex.state).holdings_delete == [("w1", "TCS")]


def test_reopened_in_same_call_upserts_from_state(ex):
    ch = sold_out(ex)
    stale = ch.positions[0]
    assert stale.qty == 0
    ch = ch.merge(order(ex, Side.BUY, qty=3, cid="c3", sec=20)).merge(tick(ex, 3900.0, 25))
    assert ch.positions[0] is ex.state.positions[("w1", "TCS")]
    rs = rows_from_changes(Changes(positions=[stale]), ex.state)
    assert rs.positions_delete == []
    assert rs.positions_upsert[0]["qty"] == 3


def test_trade_charges_json(ex):
    ch = sold_out(ex)
    t = ch.trades[0]
    t.buy_charges, t.sell_charges = 1.2, 3.4
    row = rows_from_changes(ch, ex.state).trades[0]
    assert row["charges"] == {"buy": 1.2, "sell": 3.4, "total": 4.6}
    assert row["buy_charges"] == 1.2 and row["sell_charges"] == 3.4


def test_trade_row_references_and_times(ex):
    ch = sold_out(ex)
    t = ch.trades[0]
    row = rows_from_changes(ch, ex.state).trades[0]
    assert row["sell_fill_id"] == t.sell_fill_id and row["buy_fill_id"] == t.buy_fill_id != ""
    assert row["opened_at"] == t.opened_at and row["closed_at"] == t.closed_at
    assert row["product"] == "MIS" and set(row) == {
        "id", "user_id", "wallet_id", "symbol", "product", "qty", "buy_price", "sell_price",
        "buy_charges", "sell_charges", "charges", "gross", "net", "sell_fill_id", "buy_fill_id",
        "opened_at", "closed_at"}


def test_rejected_order_row_keeps_nulls(ex):
    ch = ex.place(OrderRequest("u1", "w1", "bad", "NOPE", Side.BUY, Product.MIS,
                               OrderType.MARKET, 0), T0)
    row = rows_from_changes(ch, ex.state).orders[0]
    assert row["status"] == "REJECTED" and row["reject_reason"]
    assert row["qty"] == 0
    assert row["limit_price"] is None and row["trigger_price"] is None


def test_rejected_order_with_missing_symbol_keeps_nulls(ex):
    o = Order("o9", "u1", "w1", "bad", None, Side.BUY, Product.MIS, OrderType.MARKET, 0,
              None, None, Status.REJECTED, T0, T0, reject_reason="bad request")
    row = rows_from_changes(Changes(orders=[o]), ex.state).orders[0]
    assert row["symbol"] is None and row["qty"] == 0 and row["status"] == "REJECTED"


def test_order_and_wallet_rows(ex):
    rs = rows_from_changes(bought(ex), ex.state)
    o = rs.orders[0]
    assert set(o) == {"id", "client_order_id", "user_id", "wallet_id", "symbol", "side",
                      "product", "type", "qty", "limit_price", "trigger_price", "status",
                      "reject_reason", "triggered", "blocked_cash", "square_off", "seq",
                      "placed_at", "updated_at"}
    assert (o["side"], o["product"], o["type"], o["status"]) == ("BUY", "MIS", "MARKET", "FILLED")
    w = ex.state.wallets["w1"]
    assert rs.wallets == [{"id": "w1", "user_id": "u1", "start_amount": 100000, "cash": w.cash,
                           "blocked_cash": w.blocked_cash}]


def test_fill_row_fields(ex):
    ch = bought(ex)
    ch.fills[0].source = "catch_up"
    fill = ch.fills[0]
    row = rows_from_changes(ch, ex.state).fills[0]
    assert row["source"] == "catch_up" and row["charges"]["total"] == fill.charges["total"]
    assert row["ltp_at_fill"] == fill.ltp and row["filled_at"] == fill.at
    assert row["side"] == "BUY" and row["product"] == "MIS" and row["order_id"] == fill.order_id


def test_rows_are_plain_values(ex):
    rs = rows_from_changes(sold_out(ex), ex.state)
    values = list(all_values(rs))
    assert values
    for v in values:
        assert isinstance(v, PLAIN), v
        assert not isinstance(v, Enum), v
        assert not dataclasses.is_dataclass(v)
    for row in rs.fills:
        assert all(not isinstance(v, Enum) for v in row["charges"].values())


def test_rows_are_copies_not_live_objects(ex):
    ch = bought(ex)
    rs = rows_from_changes(ch, ex.state)
    assert rs.fills[0]["charges"] is not ch.fills[0].charges
    before = rs.wallets[0]["cash"]
    ex.state.wallets["w1"].cash = 1.0
    assert rs.wallets[0]["cash"] == before
