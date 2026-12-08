import json

import pytest

from backend.events import Hub, events_from_changes
from backend.exchange import Changes, Exchange, PriceTick
from backend.exchange.catchup import NOTE
from backend.exchange.models import ExchangeConfig, OrderRequest, OrderType, Product, Side
from engine.calendar import SessionClock, load_holidays
from tests.helpers import ist

T0 = ist("2026-12-08 10:00")


@pytest.fixture
def ex():
    n: dict[str, int] = {}

    def new_id(prefix):
        n[prefix] = n.get(prefix, 0) + 1
        return f"{prefix}{n[prefix]}"

    e = Exchange(ExchangeConfig(frozenset({"TCS"})), SessionClock(load_holidays()), new_id)
    e.open_wallet("u1", 100000, ist("2026-12-08 09:00"))
    e.open_wallet("u2", 50000, ist("2026-12-08 09:00"))
    e.state.last_ticks["TCS"] = PriceTick("TCS", 3900.0, T0)
    return e


def buy(ex, wallet="w1", user="u1", cid="c1"):
    return ex.place(OrderRequest(user, wallet, cid, "TCS", Side.BUY, Product.MIS,
                                 OrderType.MARKET, 10), T0)


def filled(ex):
    ch = buy(ex)
    return ch.merge(ex.on_tick(PriceTick("TCS", 3900.0, T0.replace(second=5))))


def wallet_id(ex, user):
    return next(w.id for w in ex.state.wallets.values() if w.user_id == user)


def test_events_grouped_by_user(ex):
    ch = filled(ex)
    ch = ch.merge(Changes(wallets=[ex.state.wallets[wallet_id(ex, "u2")]]))
    ev = events_from_changes(ch, ex.state)
    assert set(ev) == {"u1", "u2"}
    assert [e["type"] for e in ev["u1"]][:3] == ["order", "fill", "wallet"]
    assert [e["type"] for e in ev["u2"]] == ["wallet"]
    w = ev["u1"][2]["wallet"]
    assert set(w) == {"id", "cash", "blocked_cash", "free_cash"}
    assert ev["u1"][0]["order"]["status"] == "FILLED"
    json.dumps(ev)


def test_events_are_snapshots_not_live_objects(ex):
    ev = events_from_changes(filled(ex), ex.state)
    before = json.dumps(ev)
    ex.on_tick(PriceTick("TCS", 4000.0, T0.replace(second=20)))
    ex.state.wallets[wallet_id(ex, "u1")].cash = 1.0
    assert json.dumps(ev) == before


def test_live_fill_has_no_note_and_catch_up_fill_has_note(ex):
    ch = filled(ex)
    ev = events_from_changes(ch, ex.state)
    fill = next(e for e in ev["u1"] if e["type"] == "fill")
    assert "note" not in fill
    ch.fills[0].source = "catch_up"
    ev = events_from_changes(ch, ex.state)
    fill = next(e for e in ev["u1"] if e["type"] == "fill")
    assert fill["note"] == NOTE == (
        "Filled while the practice exchange was offline, using minute prices.")


def test_position_event_reports_qty(ex):
    ev = events_from_changes(filled(ex), ex.state)
    pos = next(e for e in ev["u1"] if e["type"] == "position")
    assert pos["symbol"] == "TCS" and pos["qty"] == 10 and pos["avg_price"] > 0


def test_emptied_position_reports_qty_zero(ex):
    ch = filled(ex)
    pos = ch.positions[0]
    del ex.state.positions[(pos.wallet_id, pos.symbol)]
    ev = events_from_changes(ch, ex.state)
    gone = next(e for e in ev["u1"] if e["type"] == "position")
    assert gone["qty"] == 0 and gone["avg_price"] == 0.0
    assert gone["wallet_id"] == pos.wallet_id and gone["symbol"] == "TCS"


def test_trade_event(ex):
    filled(ex)
    sell = ex.place(OrderRequest("u1", "w1", "c2", "TCS", Side.SELL, Product.MIS,
                                 OrderType.MARKET, 10), T0.replace(second=10))
    sell = sell.merge(ex.on_tick(PriceTick("TCS", 3910.0, T0.replace(second=15))))
    ev = events_from_changes(sell, ex.state)
    t = next(e for e in ev["u1"] if e["type"] == "trade")["trade"]
    assert t["qty"] == 10 and t["product"] == "MIS" and "opened_at" in t
    json.dumps(ev)


class Inbox:
    def __init__(self, fail=False):
        self.msgs, self.fail, self.calls = [], fail, 0

    async def send(self, msg):
        self.calls += 1
        if self.fail:
            raise RuntimeError("socket gone")
        self.msgs.append(msg)


async def test_hub_routes_prices_to_watchers_only():
    hub, a, b = Hub(), Inbox(), Inbox()
    sa, _ = hub.connect("u1", a.send), hub.connect("u2", b.send)
    hub.watch(sa, ["TCS"])
    await hub.publish_price("TCS", 3900.0, ist("2026-12-08 10:00"))
    assert a.msgs == [{"type": "price", "symbol": "TCS", "ltp": 3900.0,
                       "at": "2026-12-08T10:00:00+05:30"}]
    assert b.msgs == []
    await hub.publish_price("INFY", 1.0, ist("2026-12-08 10:00"))
    assert len(a.msgs) == 1


async def test_hub_user_events_only_to_that_user():
    hub, a, b, a2 = Hub(), Inbox(), Inbox(), Inbox()
    hub.connect("u1", a.send), hub.connect("u2", b.send), hub.connect("u1", a2.send)
    await hub.publish_user_events({"u1": [{"type": "wallet"}, {"type": "order"}]})
    assert [m["type"] for m in a.msgs] == ["wallet", "order"]
    assert len(a2.msgs) == 2 and b.msgs == []


async def test_failing_send_is_dropped():
    hub, bad, good = Hub(), Inbox(fail=True), Inbox()
    sb = hub.connect("u1", bad.send)
    hub.connect("u1", good.send)
    hub.watch(sb, ["TCS"])
    await hub.publish_user_events({"u1": [{"type": "wallet"}]})
    await hub.publish_user_events({"u1": [{"type": "wallet"}]})
    await hub.publish_price("TCS", 1.0, ist("2026-12-08 10:00"))
    assert bad.calls == 1 and len(good.msgs) == 2


async def test_disconnect_and_disconnect_user():
    hub, a, b = Hub(), Inbox(), Inbox()
    sa, sb = hub.connect("u1", a.send), hub.connect("u2", b.send)
    closed = []

    async def close(code, reason):
        closed.append((code, reason))

    sa.close = close
    await hub.disconnect_user("u1", 4401, "signed out")
    assert closed == [(4401, "signed out")]
    hub.disconnect(sb)
    await hub.publish_user_events({"u1": [{"type": "x"}], "u2": [{"type": "x"}]})
    assert a.msgs == [] and b.msgs == []


async def test_hanging_send_is_dropped_and_closed_while_others_receive(monkeypatch):
    import asyncio
    import time

    import backend.events as events
    monkeypatch.setattr(events, "SEND_TIMEOUT_S", 0.05)
    hub, good = Hub(), Inbox()

    async def hang(msg):
        await asyncio.sleep(10)

    closed = []

    async def close(code, reason):
        closed.append(code)

    slow = hub.connect("u1", hang)
    slow.close = close
    hub.connect("u2", good.send)
    t = time.monotonic()
    await hub.publish_user_events({"u1": [{"type": "a"}], "u2": [{"type": "a"}]})
    assert time.monotonic() - t < 1
    assert good.msgs == [{"type": "a"}]
    assert closed == [1011]
    await hub.publish_user_events({"u1": [{"type": "b"}]})
    assert closed == [1011]  # already dropped, not touched again


async def test_failed_send_closes_the_subscription():
    hub, bad = Hub(), Inbox(fail=True)
    closed = []

    async def close(code, reason):
        closed.append((code, reason))

    sub = hub.connect("u1", bad.send)
    sub.close = close
    await hub.publish_user_events({"u1": [{"type": "a"}]})
    assert len(closed) == 1


async def test_concurrent_publishes_never_overlap_and_keep_order():
    import asyncio
    hub = Hub()
    active, overlap, got = 0, False, []

    async def send(msg):
        nonlocal active, overlap
        active += 1
        overlap = overlap or active > 1
        await asyncio.sleep(0.005)
        got.append(msg)
        active -= 1

    sub = hub.connect("u1", send)
    hub.watch(sub, ["TCS"])
    at = ist("2026-12-08 10:00")
    await asyncio.gather(
        hub.publish_user_events({"u1": [{"type": "e", "n": i} for i in range(3)]}),
        asyncio.gather(*(hub.publish_price("TCS", float(i), at) for i in range(3))),
    )
    assert not overlap and len(got) == 6
    assert [m["n"] for m in got if m["type"] == "e"] == [0, 1, 2]
    assert [m["ltp"] for m in got if m["type"] == "price"] == [0.0, 1.0, 2.0]
