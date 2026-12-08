import dataclasses
import json
import datetime as dt

import pytest

from backend.exchange.charges import INTRADAY, leg_charges
from backend.exchange.exchange import Exchange
from backend.exchange.models import OrderRequest, OrderType, PriceTick, Product, Side, Status
from engine.calendar import SessionClock
from tests.helpers import ist


@pytest.fixture
def setup(config, clock, ids):
    def make(cash=100000, tick_at="2026-12-08 10:00"):
        ex = Exchange(config, clock, ids)
        w = ex.open_wallet("u1", cash, ist("2026-12-08 09:00")).wallets[0].id
        ex.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, ist(tick_at))
        return ex, w
    return make


def test_limit_buy_blocks_cash(setup, req):
    ex, w = setup()
    ch = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), ist("2026-12-08 10:00"))
    o = ch.result
    assert o.status == Status.OPEN
    expected = round(38900 + leg_charges(Side.BUY, 10, 3890.0, INTRADAY)["total"], 2)
    assert round(ex.state.wallets[w].blocked_cash, 2) == expected
    assert o.blocked_cash == expected
    assert ch.wallets[0].id == w


def test_duplicate_client_id_returns_same_order(setup, req):
    ex, _ = setup()
    t = ist("2026-12-08 10:00")
    first = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), t).result
    ch = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), t)
    assert ch.notes == ["duplicate"]
    assert ch.orders == [first]
    assert len(ex.state.orders) == 1


def test_rejects_when_calendar_missing(config, ids, req):
    # A fixed 2026-only calendar, so the test does not depend on the shipped holidays file.
    ex = Exchange(config, SessionClock({"2026-12-25": "Christmas"}), ids)
    ex.open_wallet("u1", 100000, ist("2026-12-08 09:00"))
    ex.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, ist("2026-12-08 10:00"))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2027-01-04 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Trading calendar for 2027 is not loaded"


def test_rejects_market_closed(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 15:30")).result
    assert o.reject_reason == "Market closed"
    assert ex.state.wallets["w1"].blocked_cash == 0


def test_mis_buy_after_1500_rejected(setup, req):
    ex, _ = setup(tick_at="2026-12-08 15:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 15:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Intraday entries close at 15:00"


def test_stale_price_rejected(setup, req):
    ex, _ = setup()
    now = ist("2026-12-08 10:01") + dt.timedelta(seconds=1)  # tick from 10:00 is 61 s old
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), now).result
    assert o.reject_reason == "Price not live right now"


def test_not_enough_cash(setup, req):
    ex, _ = setup(cash=10000)
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), ist("2026-12-08 10:00")).result
    assert o.reject_reason == "Not enough free cash"
    assert ex.state.wallets["w1"].blocked_cash == 0


def test_cannot_sell_unheld_shares(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "CNC", "LIMIT", 1, limit=3950.0), ist("2026-12-08 10:00")).result
    assert o.reject_reason == "Not enough shares to sell"


def test_sell_stop_above_price_rejected(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "MIS", "SL-M", 1, trigger=3950.0), ist("2026-12-08 10:00")).result
    assert o.reject_reason == "Trigger price already crossed"


def test_cancel_releases_cash(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    ch = ex.cancel(o.id, "u1", t)
    assert ex.state.wallets[w].blocked_cash == 0
    assert ch.result.status == Status.CANCELLED
    assert ex.state.orders[o.id].blocked_cash == 0


def test_modify_reblocks(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    ch = ex.modify(o.id, "u1", t, limit_price=3880.0)
    expected = round(38800 + leg_charges(Side.BUY, 10, 3880.0, INTRADAY)["total"], 2)
    assert ch.result.limit_price == 3880.0
    assert ex.state.wallets[w].blocked_cash == expected
    assert ex.state.orders[o.id].blocked_cash == expected


def test_cannot_cancel_others_order(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    ch = ex.cancel(o.id, "u2", t)
    assert ch.notes == ["Not your order"]
    assert ex.state.orders[o.id].status == Status.OPEN
    assert ex.state.wallets[w].blocked_cash == o.blocked_cash


def test_negative_limit_price_rejected(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 100, limit=-1000.0), ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Price must be greater than 0"
    assert ex.state.wallets[w].blocked_cash == 0
    assert o.blocked_cash == 0


def test_zero_trigger_rejected(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "MIS", "SL-M", 1, trigger=0.0), ist("2026-12-08 10:00")).result
    assert o.reject_reason == "Price must be greater than 0"


def test_modify_negative_price_leaves_order_unchanged(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    blocked = ex.state.wallets[w].blocked_cash
    ch = ex.modify(o.id, "u1", t, limit_price=-5.0)
    assert ch.notes == ["Price must be greater than 0"]
    assert ex.state.orders[o.id].limit_price == 3890.0
    assert ex.state.orders[o.id].blocked_cash == blocked
    assert ex.state.wallets[w].blocked_cash == blocked


def test_other_users_wallet_rejected(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0, user="u2", wallet=w),
                 ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Not your wallet"
    assert ex.state.wallets[w].blocked_cash == 0


def test_naive_datetime_raises(setup, req):
    ex, _ = setup()
    naive = dt.datetime(2026, 12, 8, 10, 0)
    with pytest.raises(ValueError):
        ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), naive)
    assert ex.state.orders == {}
    o = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 10:00")).result
    with pytest.raises(ValueError):
        ex.cancel(o.id, "u1", naive)
    with pytest.raises(ValueError):
        ex.modify(o.id, "u1", naive, qty=2)
    with pytest.raises(ValueError):
        ex.open_wallet("u3", 100, naive)


def test_sub_tick_price_rejected_on_place(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=1e-7), ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Price must be a multiple of ₹0.05"
    assert ex.state.wallets[w].blocked_cash == 0


def test_sub_tick_price_rejected_on_modify(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    blocked = o.blocked_cash
    ch = ex.modify(o.id, "u1", t, limit_price=1e-7)
    assert ch.notes == ["Price must be a multiple of ₹0.05"]
    assert ex.state.orders[o.id].blocked_cash == blocked
    assert ex.state.orders[o.id].limit_price == 3890.0
    assert ex.state.wallets[w].blocked_cash == blocked


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "100", True])
def test_invalid_price_rejected_on_place(setup, req, bad):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=bad), ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Invalid price"
    assert ex.state.wallets[w].blocked_cash == 0


def test_nan_price_rejected_on_modify(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    blocked = o.blocked_cash
    ch = ex.modify(o.id, "u1", t, limit_price=float("nan"))
    assert ch.notes == ["Invalid price"]
    assert ex.state.orders[o.id].limit_price == 3890.0
    assert ex.state.wallets[w].blocked_cash == blocked


def test_near_tick_price_stored_normalised(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0000009), ist("2026-12-08 10:00")).result
    assert o.status == Status.OPEN
    assert o.limit_price == 3890.0


@pytest.mark.parametrize("amount", [float("nan"), -1000, 0, float("inf"), True])
def test_open_wallet_rejects_bad_amounts(setup, amount):
    ex, _ = setup()
    with pytest.raises(ValueError):
        ex.open_wallet("u9", amount, ist("2026-12-08 10:00"))


def test_unused_price_field_rejected_on_place(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0, trigger=3895.0), t).result
    assert o.reject_reason == "Price not used by this order type"
    o = ex.place(req("c2", "TCS", "BUY", "MIS", "SL-M", 1, limit=3890.0, trigger=3950.0), t).result
    assert o.reject_reason == "Price not used by this order type"
    o = ex.place(req("c3", "TCS", "BUY", "MIS", "MARKET", 1, limit=3890.0), t).result
    assert o.reject_reason == "Price not used by this order type"
    assert ex.state.wallets[w].blocked_cash == 0


def test_unused_price_field_rejected_on_modify(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), t).result
    blocked = o.blocked_cash
    ch = ex.modify(o.id, "u1", t, trigger_price=3800.0)
    assert ch.notes == ["Price not used by this order type"]
    assert ex.state.orders[o.id].trigger_price is None
    assert ex.state.wallets[w].blocked_cash == blocked


def test_utc_aware_now_is_converted_to_ist(setup, req):
    ex, _ = setup()
    now_utc = ist("2026-12-08 10:00").astimezone(dt.timezone.utc)
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), now_utc).result
    assert o.status == Status.OPEN
    assert o.placed_at.utcoffset() == ist("2026-12-08 10:00").utcoffset()
    assert o.placed_at.hour == 10


def test_is_stale_naive_raises(setup):
    ex, _ = setup()
    with pytest.raises(ValueError):
        ex.is_stale("TCS", dt.datetime(2026, 12, 8, 10, 0))


def test_huge_qty_and_price_rejected_on_place(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10**9, limit=1e300), t).result
    assert o.status == Status.REJECTED
    o = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 10**306, limit=3890.0), t).result
    assert o.reject_reason == "Quantity must be a whole number of at least 1"
    assert ex.state.wallets[w].blocked_cash == 0


def test_huge_qty_rejected_on_modify(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    blocked = o.blocked_cash
    ch = ex.modify(o.id, "u1", t, qty=10**306)
    assert ch.notes == ["Quantity must be a whole number of at least 1"]
    assert ex.state.orders[o.id].qty == 10
    assert ex.state.orders[o.id].blocked_cash == blocked
    assert ex.state.wallets[w].blocked_cash == blocked


@pytest.mark.parametrize("bad", [1e308, 10**400])
def test_huge_price_is_invalid_not_an_exception(setup, req, bad):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=bad), ist("2026-12-08 10:00")).result
    assert o.reject_reason == "Invalid price"
    assert ex.state.wallets[w].blocked_cash == 0


def test_rejected_order_stores_clean_values(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=float("nan")), ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.limit_price is None
    json.dumps(dataclasses.asdict(o), default=str, allow_nan=False)
    assert o == o
    o2 = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", float("nan"), limit=3890.0), ist("2026-12-08 10:00")).result
    assert o2.qty == 0 and o2.limit_price == 3890.0
    json.dumps(dataclasses.asdict(o2), default=str, allow_nan=False)


@pytest.mark.parametrize("amount", [0.001, 10**400, 2e9])
def test_open_wallet_rejects_tiny_and_huge(setup, amount):
    ex, _ = setup()
    with pytest.raises(ValueError):
        ex.open_wallet("u9", amount, ist("2026-12-08 10:00"))


@pytest.mark.parametrize("field,bad", [
    ("side", float("nan")), ("side", "FOO"), ("side", None),
    ("product", float("nan")), ("product", "FOO"), ("product", None),
    ("type", float("nan")), ("type", "FOO"), ("type", None),
])
def test_invalid_enum_rejected_on_place(setup, field, bad):
    ex, w = setup()
    values = dict(side=Side.BUY, product=Product.MIS, type=OrderType.MARKET)
    values[field] = bad
    r = OrderRequest("u1", w, "c1", "TCS", values["side"], values["product"], values["type"], 1)
    o = ex.place(r, ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Invalid order"
    assert getattr(o, field) is None
    assert ex.state.wallets[w].blocked_cash == 0
    json.dumps(dataclasses.asdict(o), default=str, allow_nan=False)


def test_rejected_order_with_bad_symbol_stores_none(setup, req):
    ex, _ = setup()
    r = OrderRequest("u1", "w1", "c1", "ZZZ", Side.BUY, Product.MIS, OrderType.MARKET, 1)
    o = ex.place(r, ist("2026-12-08 10:00")).result
    assert o.status == Status.REJECTED
    assert o.symbol is None
    json.dumps(dataclasses.asdict(o), default=str, allow_nan=False)


def test_invalid_type_rejected_on_modify(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).result
    blocked = o.blocked_cash
    ex.state.orders[o.id].type = "FOO"
    ch = ex.modify(o.id, "u1", t, limit_price=3880.0)
    assert ch.notes == ["Invalid order"]
    assert ex.state.orders[o.id].limit_price == 3890.0
    assert ex.state.wallets[w].blocked_cash == blocked
