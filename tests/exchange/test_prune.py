"""Exchange.prune(before_day): finished orders of closed earlier days leave the state."""
import datetime as dt
import json

import pytest

from backend.exchange.exchange import Exchange
from backend.exchange.models import PriceTick, Status
from backend.exchange.serialize import state_from_dict, state_to_dict
from tests.exchange.conftest import ist

D1, D2, D3 = dt.date(2026, 12, 8), dt.date(2026, 12, 9), dt.date(2026, 12, 10)


def t(d: dt.date, hhmm: str, s: int = 0) -> dt.datetime:
    return ist(f"{d.isoformat()} {hhmm}") + dt.timedelta(seconds=s)


@pytest.fixture
def ex(config, clock, ids, req):
    """D1: a filled CNC buy, a cancelled order, a rejected one, an MIS round trip squared off
    by the system, an order left OPEN at the close ("Day ended"). D2: open, with an OPEN order
    and a filled one."""
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 1_000_000, t(D1, "09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t(D1, "10:00")))
    ex.place(req("fill", "TCS", "BUY", "CNC", "MARKET", 2), t(D1, "10:00"))
    c = ex.place(req("cxl", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.0), t(D1, "10:00")).result
    ex.cancel(c.id, "u1", t(D1, "10:00", 1))
    ex.place(req("rej", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3800.03), t(D1, "10:00"))
    ex.place(req("mis", "TCS", "BUY", "MIS", "MARKET", 1), t(D1, "10:00"))
    ex.place(req("day", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3000.0), t(D1, "10:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t(D1, "10:00", 1)))
    ex.on_time(t(D1, "15:10"))
    ex.on_tick(PriceTick("TCS", 3900.0, t(D1, "15:10", 1)))
    ex.on_time(t(D1, "15:30"))
    assert D1.isoformat() in ex.state.closed_days
    ex.on_tick(PriceTick("TCS", 3900.0, t(D2, "10:00")))
    ex.place(req("d2open", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3000.0), t(D2, "10:00"))
    ex.place(req("d2fill", "TCS", "BUY", "CNC", "MARKET", 1), t(D2, "10:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t(D2, "10:00", 1)))
    return ex


def by_client(ex):
    return {o.client_order_id.split("-")[0]: o.status for o in ex.state.orders.values()}


def test_prune_drops_only_finished_orders_of_closed_earlier_days(ex):
    assert by_client(ex) == {"fill": Status.FILLED, "cxl": Status.CANCELLED,
                             "rej": Status.REJECTED, "mis": Status.FILLED,
                             "squareoff": Status.FILLED, "day": Status.CANCELLED,
                             "d2open": Status.OPEN, "d2fill": Status.FILLED}
    seq, wallets = ex.state.order_seq, state_to_dict(ex.state)["wallets"]
    assert ex.prune(D2) == 6
    assert by_client(ex) == {"d2open": Status.OPEN, "d2fill": Status.FILLED}
    assert ex.state.order_seq == seq  # never reused
    assert state_to_dict(ex.state)["wallets"] == wallets
    assert ex.prune(D2) == 0


def test_prune_never_touches_an_open_day(ex):
    assert ex.prune(D3) == 6  # D2 is not closed: its FILLED order stays
    assert "d2fill" in by_client(ex)
    assert ex.prune(D1) == 0  # nothing before D1


def test_prune_keeps_an_order_updated_on_an_open_day(ex, req):
    """A D2 order still OPEN at D2's end is cancelled "Day ended" by a D3 call; it only goes
    once D3 is closed too."""
    ex.on_tick(PriceTick("TCS", 3900.0, t(D3, "10:00")))  # closes D2 at D3 10:00
    o = next(o for o in ex.state.orders.values() if o.client_order_id == "d2open")
    assert o.status == Status.CANCELLED and o.updated_at.date() == D3
    ex.prune(D3)
    assert set(by_client(ex)) == {"d2open"}
    ex.on_time(t(D3, "15:30"))
    assert ex.prune(dt.date(2026, 12, 11)) == 1 and ex.state.orders == {}


def test_prune_drops_orders_rejected_on_a_weekend(config, clock, ids, req):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 1000, t(dt.date(2026, 12, 12), "09:00"))
    ex.place(req("sat", "TCS", "BUY", "CNC", "MARKET", 1), t(dt.date(2026, 12, 12), "10:00"))
    assert ex.prune(dt.date(2026, 12, 12)) == 0
    assert ex.prune(dt.date(2026, 12, 13)) == 1


def test_prune_then_save_and_reload(ex, config, clock, ids, req):
    ex.prune(D2)
    saved = json.loads(json.dumps(state_to_dict(ex.state), allow_nan=False))
    st = state_from_dict(saved)
    assert state_to_dict(st) == saved
    ex2 = Exchange(config, clock, ids, state=st)
    o = ex2.place(req("new", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3000.0),
                  t(D2, "10:01")).result
    assert o.seq == saved["order_seq"] and st.order_seq == o.seq + 1
    assert len({x.seq for x in ex2.state.orders.values()}) == len(ex2.state.orders)
    state_from_dict(state_to_dict(ex2.state))


def test_pruned_client_id_is_no_longer_deduplicated(ex, req):
    """Documented: after a prune, dedupe of old client_order_ids is the host's job."""
    ex.prune(D2)
    ch = ex.place(req("fill", "TCS", "BUY", "CNC", "LIMIT", 1, limit=3000.0), t(D2, "10:00", 30))
    assert ch.notes == [] and ch.result.status == Status.OPEN


@pytest.mark.parametrize("bad", [None, "2026-12-09", dt.datetime(2026, 12, 9, tzinfo=dt.UTC)])
def test_prune_needs_a_date(ex, bad):
    with pytest.raises(ValueError):
        ex.prune(bad)
