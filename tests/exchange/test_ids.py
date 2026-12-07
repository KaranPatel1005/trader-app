"""Every new id goes through Exchange._take_id: valid, and never one already in use."""
import json

import pytest

from backend.exchange.exchange import Exchange
from backend.exchange.models import PriceTick, Status
from backend.exchange.serialize import state_from_dict, state_to_dict
from tests.exchange.conftest import ist

T = ist("2026-12-08 10:00")


def counter():
    c: dict[str, int] = {}

    def new_id(prefix):
        c[prefix] = c.get(prefix, 0) + 1
        return f"{prefix}{c[prefix]}"
    return new_id


def test_restart_with_a_fresh_counter_refuses_to_overwrite_an_order(config, clock, req):
    """Repro p3_id_collision: a fresh counter after restore used to replace o1, strand its
    blocked cash and make the state unloadable."""
    ex = Exchange(config, clock, counter())
    w = ex.open_wallet("u1", 100000, ist("2026-12-08 09:00")).wallets[0].id
    ex.on_tick(PriceTick("TCS", 3900.0, T))
    o1 = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 10, limit=3800.0), T).result
    saved = state_to_dict(ex.state)
    ex2 = Exchange(config, clock, counter(), state=state_from_dict(json.loads(json.dumps(saved))))
    ex2.on_tick(PriceTick("TCS", 3900.0, ist("2026-12-08 10:01")))
    before = state_to_dict(ex2.state)
    with pytest.raises(ValueError, match="already in use"):
        ex2.place(req("c2", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3700.0),
                  ist("2026-12-08 10:01"))
    assert state_to_dict(ex2.state) == before  # nothing stored, order_seq unchanged
    assert ex2.state.orders[o1.id].client_order_id == "c1"
    state_from_dict(state_to_dict(ex2.state))  # still loads


def test_open_wallet_refuses_a_used_wallet_id(config, clock):
    ex = Exchange(config, clock, lambda p: "w1")
    ex.open_wallet("u1", 100, T)
    with pytest.raises(ValueError, match="already in use"):
        ex.open_wallet("u2", 100, T)
    assert list(ex.state.wallets) == ["w1"] and ex.state.wallets["w1"].user_id == "u1"


@pytest.mark.parametrize("bad", ["", "a|b", None, 7, "\ud800"])
def test_invalid_ids_are_refused_before_any_change(config, clock, req, bad):
    ex = Exchange(config, clock, lambda p: bad)
    with pytest.raises(ValueError, match="invalid id"):
        ex.open_wallet("u1", 100, T)
    assert ex.state.wallets == {}


def ids_with(override):
    """A counter, except that override(prefix, normal_id) may replace the id."""
    nxt = counter()
    return lambda p: override(p, nxt(p))


def test_square_off_order_id_is_checked(config, clock, req):
    ex = Exchange(config, clock, ids_with(lambda p, i: "o1" if p == "o" else i))
    ex.open_wallet("u1", 100000, T)
    ex.on_tick(PriceTick("TCS", 3900.0, T))
    ex.place(req("b", "TCS", "BUY", "MIS", "MARKET", 1), T)  # o1
    ex.on_tick(PriceTick("TCS", 3900.0, T.replace(second=1)))
    with pytest.raises(ValueError, match="already in use"):
        ex.on_time(ist("2026-12-08 15:10"))  # the square-off would get o1 again
    assert [o.id for o in ex.state.orders.values()] == ["o1"]


@pytest.mark.parametrize("prefix", ["f", "t"])
def test_invalid_fill_or_trade_id_refused_before_the_fill(config, clock, req, prefix):
    armed = []
    ex = Exchange(config, clock, ids_with(lambda p, i: "x|y" if armed and p == prefix else i))
    ex.open_wallet("u1", 100000, T)
    ex.on_tick(PriceTick("TCS", 3900.0, T))
    ex.place(req("b", "TCS", "BUY", "CNC", "MARKET", 3), T)
    ex.on_tick(PriceTick("TCS", 3900.0, T.replace(second=1)))  # a holding of 3, one lot
    side = "SELL" if prefix == "t" else "BUY"
    o = ex.place(req("x", "TCS", side, "CNC", "MARKET", 1), T.replace(second=2)).result
    assert o.status == Status.OPEN
    armed.append(True)
    before = state_to_dict(ex.state)
    with pytest.raises(ValueError, match="invalid id"):
        ex.on_tick(PriceTick("TCS", 3900.0, T.replace(second=3)))
    after = state_to_dict(ex.state)
    assert after["last_ticks"] != before["last_ticks"]  # the tick itself is stored first
    after["last_ticks"] = before["last_ticks"]
    assert after == before and o.status == Status.OPEN
    state_from_dict(state_to_dict(ex.state))


def test_repeated_trade_id_within_one_fill_refused(config, clock, req):
    armed = []
    ex = Exchange(config, clock, ids_with(lambda p, i: "tX" if armed and p == "t" else i))
    ex.open_wallet("u1", 1_000_000, T)
    ex.on_tick(PriceTick("TCS", 3900.0, T))
    ex.place(req("b1", "TCS", "BUY", "CNC", "MARKET", 1), T)
    ex.place(req("b2", "TCS", "BUY", "CNC", "MARKET", 1), T)
    ex.on_tick(PriceTick("TCS", 3900.0, T.replace(second=1)))  # two lots
    ex.place(req("s", "TCS", "SELL", "CNC", "MARKET", 2), T.replace(second=2))
    armed.append(True)
    before = state_to_dict(ex.state)
    with pytest.raises(ValueError, match="repeated"):
        ex.on_tick(PriceTick("TCS", 3900.0, T.replace(second=3)))
    after = state_to_dict(ex.state)
    after["last_ticks"] = before["last_ticks"]
    assert after == before
