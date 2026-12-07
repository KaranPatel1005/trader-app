"""Changes.merge, Changes.result and Position.avg_price."""
import datetime as dt

import pytest

from backend.exchange.exchange import Exchange
from backend.exchange.models import (
    Changes, Lot, OrderRequest, OrderType, Position, PriceTick, Product, Side, Status, Wallet,
)
from tests.exchange.conftest import ist


def _order(ex_order_id, user="u1"):
    return type("O", (), {"id": ex_order_id, "user_id": user})()


def _pos(wallet, symbol, lots=()):
    return Position(wallet, "u1", symbol, list(lots))


def test_merge_latest_wins_and_moves_to_the_end():
    a1, b, a2 = _order("a"), _order("b"), _order("a")
    out = Changes(orders=[a1, b]).merge(Changes(orders=[a2]))
    assert [o.id for o in out.orders] == ["b", "a"]
    assert out.orders[1] is a2  # the latest object for id "a"


def test_merge_keeps_first_seen_order_otherwise():
    w1, w2, w3 = (Wallet(f"w{i}", "u", 1, 1) for i in (1, 2, 3))
    out = Changes(wallets=[w2, w1], notes=["x"]).merge(Changes(wallets=[w3], notes=["y", "x"]))
    assert [w.id for w in out.wallets] == ["w2", "w1", "w3"]
    assert out.notes == ["y", "x"]  # a repeated note collapses to its latest place


def test_merge_positions_and_holdings_key_on_wallet_and_symbol():
    p1, p2, p3 = _pos("w1", "TCS"), _pos("w1", "INFY"), _pos("w1", "TCS")
    out = Changes(positions=[p1, p2]).merge(Changes(positions=[p3]))
    assert out.positions == [p2, p3] and out.positions[1] is p3


def test_merge_covers_every_list_and_leaves_inputs_alone():
    left = Changes(orders=[_order("o")], fills=[_order("f")], trades=[_order("t")])
    right = Changes(holdings=[_pos("w", "S")])
    out = left.merge(right)
    assert [len(getattr(out, n)) for n in ("orders", "fills", "trades", "holdings")] == [1] * 4
    assert left.holdings == [] and right.orders == []


@pytest.mark.parametrize("left,right,expected", [
    ("A", None, "A"), (None, "B", "B"), ("A", "B", "B"), (None, None, None)])
def test_merge_keeps_a_non_none_result_from_either_side(left, right, expected):
    objs = {"A": _order("a"), "B": _order("b"), None: None}
    out = Changes(result=objs[left]).merge(Changes(result=objs[right]))
    assert out.result is objs[expected]


def test_avg_price_is_qty_weighted_over_lots():
    at = ist("2026-12-08 10:00")
    pos = _pos("w1", "TCS", [Lot(10, 100.0, 1.0, at), Lot(30, 104.0, 2.0, at)])
    assert pos.qty == 40
    assert pos.avg_price == pytest.approx(103.0)


def test_avg_price_of_an_empty_position_is_zero():
    assert _pos("w1", "TCS").avg_price == 0.0


# ---- result ------------------------------------------------------------------------------

def test_duplicate_retry_next_day_returns_own_order_as_result(config, clock, ids):
    """Repro p1_dup_orders0: the next-day close used to push another user's order to
    orders[0]."""
    ex = Exchange(config, clock, ids)
    wa = ex.open_wallet("alice", 100000, ist("2026-12-08 09:00")).wallets[0].id
    wb = ex.open_wallet("bob", 100000, ist("2026-12-08 09:00")).wallets[0].id
    ten = ist("2026-12-08 10:00")
    ex.on_tick(PriceTick("TCS", 3900.0, ten))
    ex.on_tick(PriceTick("INFY", 1500.0, ten))
    alice = OrderRequest("alice", wa, "c1", "TCS", Side.BUY, Product.CNC, OrderType.LIMIT, 1,
                         3800.0)
    a = ex.place(alice, ten + dt.timedelta(seconds=3)).result
    b = ex.place(OrderRequest("bob", wb, "x9", "INFY", Side.BUY, Product.CNC, OrderType.LIMIT,
                              1, 1400.0), ten + dt.timedelta(seconds=2)).result
    ch = ex.place(alice, ist("2026-12-09 09:20"))
    assert ch.notes == ["duplicate"]
    assert ch.result is a and ch.result.user_id == "alice"
    assert b in ch.orders and a in ch.orders  # both closed "Day ended" by the same call
    assert a.status == Status.CANCELLED


def test_cancel_and_modify_result_survive_the_earlier_day_close(config, clock, ids):
    ex = Exchange(config, clock, ids)
    w = ex.open_wallet("u1", 1_000_000, ist("2026-12-08 09:00")).wallets[0].id
    w2 = ex.open_wallet("u2", 1_000_000, ist("2026-12-08 09:00")).wallets[0].id
    ex.on_tick(PriceTick("TCS", 3900.0, ist("2026-12-08 10:00")))
    ex.place(OrderRequest("u2", w2, "z", "TCS", Side.BUY, Product.CNC, OrderType.LIMIT, 1,
                          3800.0), ist("2026-12-08 10:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, ist("2026-12-09 10:00")))  # closes 12-08
    o = ex.place(OrderRequest("u1", w, "a", "TCS", Side.BUY, Product.CNC, OrderType.LIMIT, 1,
                              3800.0), ist("2026-12-09 10:00")).result
    m = ex.modify(o.id, "u1", ist("2026-12-09 10:00"), limit_price=3810.0)
    assert m.result is o and o.limit_price == 3810.0
    c = ex.cancel(o.id, "u1", ist("2026-12-09 10:00"))
    assert c.result is o and o.status == Status.CANCELLED


def test_refused_modify_and_cancel_have_no_result(config, clock, ids):
    ex = Exchange(config, clock, ids)
    w = ex.open_wallet("u1", 1_000_000, ist("2026-12-08 09:00")).wallets[0].id
    ex.on_tick(PriceTick("TCS", 3900.0, ist("2026-12-08 10:00")))
    o = ex.place(OrderRequest("u1", w, "a", "TCS", Side.BUY, Product.CNC, OrderType.LIMIT, 1,
                              3800.0), ist("2026-12-08 10:00")).result
    t = ist("2026-12-08 10:00")
    for ch in (ex.modify(o.id, "u2", t, limit_price=3810.0), ex.cancel(o.id, "u2", t),
               ex.modify("nope", "u1", t), ex.cancel("nope", "u1", t)):
        assert ch.result is None and ch.orders == [] and len(ch.notes) == 1


def test_rejected_place_result_is_the_rejected_order(config, clock, ids):
    ex = Exchange(config, clock, ids)
    w = ex.open_wallet("u1", 1_000_000, ist("2026-12-08 09:00")).wallets[0].id
    ch = ex.place(OrderRequest("u1", w, "a", "TCS", Side.BUY, Product.CNC, OrderType.MARKET, 1),
                  ist("2026-12-08 10:00"))
    assert ch.result.status == Status.REJECTED
    assert ch.result.reject_reason == "Price not live right now"


def test_other_calls_have_no_result(config, clock, ids):
    ex = Exchange(config, clock, ids)
    assert ex.open_wallet("u1", 100, ist("2026-12-08 09:00")).result is None
    assert ex.on_tick(PriceTick("TCS", 3900.0, ist("2026-12-08 10:00"))).result is None
    assert ex.on_time(ist("2026-12-08 15:31")).result is None
