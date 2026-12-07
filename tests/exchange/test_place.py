import datetime as dt

import pytest

from backend.exchange.charges import INTRADAY, leg_charges
from backend.exchange.exchange import Exchange
from backend.exchange.models import PriceTick, Side, Status
from tests.exchange.conftest import ist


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
    o = ch.orders[0]
    assert o.status == Status.OPEN
    expected = round(38900 + leg_charges(Side.BUY, 10, 3890.0, INTRADAY)["total"], 2)
    assert round(ex.state.wallets[w].blocked_cash, 2) == expected
    assert o.blocked_cash == expected
    assert ch.wallets[0].id == w


def test_duplicate_client_id_returns_same_order(setup, req):
    ex, _ = setup()
    t = ist("2026-12-08 10:00")
    first = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), t).orders[0]
    ch = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), t)
    assert ch.notes == ["duplicate"]
    assert ch.orders == [first]
    assert len(ex.state.orders) == 1


def test_rejects_when_calendar_missing(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2027-01-04 10:00")).orders[0]
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Trading calendar for 2027 is not loaded"


def test_rejects_market_closed(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 15:30")).orders[0]
    assert o.reject_reason == "Market closed"
    assert ex.state.wallets["w1"].blocked_cash == 0


def test_mis_buy_after_1500_rejected(setup, req):
    ex, _ = setup(tick_at="2026-12-08 15:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 15:00")).orders[0]
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Intraday entries close at 15:00"


def test_stale_price_rejected(setup, req):
    ex, _ = setup()
    now = ist("2026-12-08 10:01") + dt.timedelta(seconds=1)  # tick from 10:00 is 61 s old
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), now).orders[0]
    assert o.reject_reason == "Price not live right now"


def test_not_enough_cash(setup, req):
    ex, _ = setup(cash=10000)
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), ist("2026-12-08 10:00")).orders[0]
    assert o.reject_reason == "Not enough free cash"
    assert ex.state.wallets["w1"].blocked_cash == 0


def test_cannot_sell_unheld_shares(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "CNC", "LIMIT", 1, limit=3950.0), ist("2026-12-08 10:00")).orders[0]
    assert o.reject_reason == "Not enough shares to sell"


def test_sell_stop_above_price_rejected(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "MIS", "SL-M", 1, trigger=3950.0), ist("2026-12-08 10:00")).orders[0]
    assert o.reject_reason == "Trigger price already crossed"


def test_cancel_releases_cash(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).orders[0]
    ch = ex.cancel(o.id, "u1", t)
    assert ex.state.wallets[w].blocked_cash == 0
    assert ch.orders[0].status == Status.CANCELLED
    assert ex.state.orders[o.id].blocked_cash == 0


def test_modify_reblocks(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).orders[0]
    ch = ex.modify(o.id, "u1", t, limit_price=3880.0)
    expected = round(38800 + leg_charges(Side.BUY, 10, 3880.0, INTRADAY)["total"], 2)
    assert ch.orders[0].limit_price == 3880.0
    assert ex.state.wallets[w].blocked_cash == expected
    assert ex.state.orders[o.id].blocked_cash == expected


def test_cannot_cancel_others_order(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).orders[0]
    ch = ex.cancel(o.id, "u2", t)
    assert ch.notes == ["Not your order"]
    assert ex.state.orders[o.id].status == Status.OPEN
    assert ex.state.wallets[w].blocked_cash == o.blocked_cash


def test_negative_limit_price_rejected(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 100, limit=-1000.0), ist("2026-12-08 10:00")).orders[0]
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Price must be greater than 0"
    assert ex.state.wallets[w].blocked_cash == 0
    assert o.blocked_cash == 0


def test_zero_trigger_rejected(setup, req):
    ex, _ = setup()
    o = ex.place(req("c1", "TCS", "SELL", "MIS", "SL-M", 1, trigger=0.0), ist("2026-12-08 10:00")).orders[0]
    assert o.reject_reason == "Price must be greater than 0"


def test_modify_negative_price_leaves_order_unchanged(setup, req):
    ex, w = setup()
    t = ist("2026-12-08 10:00")
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), t).orders[0]
    blocked = ex.state.wallets[w].blocked_cash
    ch = ex.modify(o.id, "u1", t, limit_price=-5.0)
    assert ch.notes == ["Price must be greater than 0"]
    assert ex.state.orders[o.id].limit_price == 3890.0
    assert ex.state.orders[o.id].blocked_cash == blocked
    assert ex.state.wallets[w].blocked_cash == blocked


def test_other_users_wallet_rejected(setup, req):
    ex, w = setup()
    o = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0, user="u2", wallet=w),
                 ist("2026-12-08 10:00")).orders[0]
    assert o.status == Status.REJECTED
    assert o.reject_reason == "Not your wallet"
    assert ex.state.wallets[w].blocked_cash == 0


def test_naive_datetime_raises(setup, req):
    ex, _ = setup()
    naive = dt.datetime(2026, 12, 8, 10, 0)
    with pytest.raises(ValueError):
        ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), naive)
    assert ex.state.orders == {}
    o = ex.place(req("c2", "TCS", "BUY", "MIS", "LIMIT", 1, limit=3890.0), ist("2026-12-08 10:00")).orders[0]
    with pytest.raises(ValueError):
        ex.cancel(o.id, "u1", naive)
    with pytest.raises(ValueError):
        ex.modify(o.id, "u1", naive, qty=2)
    with pytest.raises(ValueError):
        ex.open_wallet("u3", 100, naive)
