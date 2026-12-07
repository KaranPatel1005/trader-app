"""modify(): reject paths leave the state unchanged, and the MIS time rule matches place()."""
import datetime as dt

import pytest

from backend.exchange.exchange import Exchange, MIS_ENTRY_CLOSED, MIS_SQUARING_OFF
from backend.exchange.models import PriceTick, Status
from backend.exchange.serialize import state_to_dict
from tests.exchange.conftest import ist

DAY = "2026-12-08"


def at(hhmmss: str) -> dt.datetime:
    return dt.datetime.strptime(f"{DAY} {hhmmss}", "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=ist(f"{DAY} 10:00").tzinfo)


@pytest.fixture
def ex(config, clock, ids):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 10_000_000, ist(f"{DAY} 09:00"))
    return ex


def tick(ex, t, ltp=3900.0):
    ex.on_tick(PriceTick("TCS", ltp, t))


def refused(ex, order_id, now, reason, **kw):
    """modify is refused with exactly `reason` and changes nothing."""
    before = state_to_dict(ex.state)
    ch = ex.modify(order_id, "u1", now, **kw)
    assert ch.notes == [reason]
    assert ch.result is None and ch.orders == [] and ch.wallets == []
    assert state_to_dict(ex.state) == before


def test_mis_strings_are_the_place_strings():
    assert MIS_ENTRY_CLOSED == "Intraday entries close at 15:00"
    assert MIS_SQUARING_OFF == "Intraday positions are being squared off"


def test_mis_buy_cannot_grow_after_1500(ex, req):
    """Repro p4_mis_modify_after_cutoff: 1 -> 2000 shares at a marketable limit at 15:05."""
    tick(ex, at("14:59:00"))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3800.0), at("14:59:30")).result
    tick(ex, at("15:05:00"))
    new = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 2000, limit=3900.0), at("15:05:01"))
    assert new.result.reject_reason == "Intraday entries close at 15:00"
    refused(ex, o.id, at("15:05:01"), "Intraday entries close at 15:00", qty=2000,
            limit_price=3900.0)
    ch = ex.on_tick(PriceTick("TCS", 3900.0, at("15:05:02")))
    assert ch.fills == [] and o.qty == 1 and o.limit_price == 3800.0


def test_mis_buy_any_modify_refused_after_1500(ex, req):
    """probe_time P1: even a price-only change or a smaller qty."""
    tick(ex, at("14:59:00"))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 5, limit=3800.0), at("14:59:30")).result
    tick(ex, at("15:00:00"))
    refused(ex, o.id, at("15:00:00"), MIS_ENTRY_CLOSED, limit_price=3810.0)
    refused(ex, o.id, at("15:05:20"), MIS_ENTRY_CLOSED, qty=1)


def test_mis_buy_modify_refused_once_day_squared_off(ex, req):
    tick(ex, at("14:00:00"))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 5, limit=3800.0), at("14:00:00")).result
    ex.state.squared_off_days.add(DAY)  # e.g. a restored state that already ran the 15:10 step
    refused(ex, o.id, at("14:00:10"), MIS_ENTRY_CLOSED, limit_price=3810.0)


def test_mis_buy_modify_allowed_before_1500(ex, req):
    tick(ex, at("14:59:00"))
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3800.0), at("14:59:00")).result
    ch = ex.modify(o.id, "u1", at("14:59:59"), qty=2)
    assert ch.notes == [] and ch.result is o and o.qty == 2


def test_mis_sell_modify_allowed_before_1510_refused_from_1510(ex, req):
    tick(ex, at("10:00:00"))
    ex.place(req("b", "TCS", "BUY", "MIS", "MARKET", 10), at("10:00:00"))
    tick(ex, at("10:00:01"))
    s = ex.place(req("s", "TCS", "SELL", "MIS", "LIMIT", 5, limit=4000.0), at("10:00:02")).result
    tick(ex, at("15:09:00"))
    ch = ex.modify(s.id, "u1", at("15:09:30"), limit_price=3990.0)
    assert ch.notes == [] and s.limit_price == 3990.0
    refused(ex, s.id, at("15:10:00"), "Intraday positions are being squared off",
            limit_price=3980.0)


def test_mis_sell_modify_refused_once_day_squared_off(ex, req):
    tick(ex, at("10:00:00"))
    ex.place(req("b", "TCS", "BUY", "MIS", "MARKET", 10), at("10:00:00"))
    tick(ex, at("10:00:01"))
    s = ex.place(req("s", "TCS", "SELL", "MIS", "LIMIT", 5, limit=4000.0), at("10:00:02")).result
    ex.state.squared_off_days.add(DAY)
    refused(ex, s.id, at("10:00:10"), MIS_SQUARING_OFF, limit_price=3990.0)


def test_cnc_modify_allowed_after_1500(ex, req):
    tick(ex, at("14:59:00"))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), at("14:59:00")).result
    tick(ex, at("15:20:00"))
    ch = ex.modify(o.id, "u1", at("15:20:00"), qty=3)
    assert ch.notes == [] and o.qty == 3


def test_modify_not_open_order(ex, req):
    tick(ex, at("10:00:00"))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), at("10:00:00")).result
    ex.cancel(o.id, "u1", at("10:00:01"))
    assert o.status == Status.CANCELLED
    refused(ex, o.id, at("10:00:02"), "Order is not open", limit_price=3810.0)


def test_modify_filled_order_is_not_open(ex, req):
    tick(ex, at("10:00:00"))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 1), at("10:00:00")).result
    tick(ex, at("10:00:01"))
    assert o.status == Status.FILLED
    refused(ex, o.id, at("10:00:02"), "Order is not open", qty=2)


def test_modify_market_order_refused(ex, req):
    tick(ex, at("10:00:00"))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "MARKET", 1), at("10:00:00")).result
    refused(ex, o.id, at("10:00:00"), "Market orders cannot be modified", qty=2)


def test_modify_validation_reject_leaves_state_unchanged(ex, req):
    tick(ex, at("10:00:00"))
    o = ex.place(req("c1", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), at("10:00:00")).result
    refused(ex, o.id, at("10:00:00"), "Not enough free cash", qty=5000)
    refused(ex, o.id, at("10:00:00"), "Price must be a multiple of ₹0.05", limit_price=3800.03)
