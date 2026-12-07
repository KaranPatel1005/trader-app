"""State save/restore: exact round trips (no dependence on dict order), id checks at the API
boundary, and state_from_dict's rejection of inconsistent states."""
import copy
import datetime as dt
import json
import random

import pytest

from backend.exchange import (
    Exchange, ExchangeConfig, OrderRequest, OrderType, PriceTick, Product, Side, Status,
    state_from_dict, state_to_dict,
)
from engine.core import Bar
from tests.exchange.conftest import ist

DAY = "2026-12-08"
SYMBOLS = ("HAL", "INFY", "TCS")


class Ids:
    """A counter id generator that can be copied at a save point."""

    def __init__(self, counts=None):
        self.counts = dict(counts or {})

    def __call__(self, prefix: str) -> str:
        self.counts[prefix] = self.counts.get(prefix, 0) + 1
        return f"{prefix}{self.counts[prefix]}"

    def copy(self):
        return Ids(self.counts)


def t(hhmm: str, s: int = 0) -> dt.datetime:
    return ist(f"{DAY} {hhmm}") + dt.timedelta(seconds=s)


def reloaded(ex, new_id, config, clock):
    """`ex` saved as JSON text and loaded into a new Exchange using `new_id` (ids are not part
    of the state, so the caller passes a copy of the counter)."""
    text = json.dumps(state_to_dict(ex.state), allow_nan=False)
    return Exchange(config, clock, new_id, state=state_from_dict(json.loads(text)))


def buy(user, wallet, cid, qty, symbol="TCS", product="MIS"):
    return OrderRequest(user, wallet, cid, symbol, Side.BUY, Product(product), OrderType.MARKET,
                        qty)


# ---- round trips that used to diverge -----------------------------------------------------

def test_round_trip_multi_wallet_square_off(config, clock):
    ids = Ids()
    a = Exchange(config, clock, ids)
    a.open_wallet("u1", 100000, t("09:00"))
    a.open_wallet("u2", 100000, t("09:00"))
    a.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    a.place(buy("u2", "w2", "c1", 3), t("10:00", 1))  # w2's position is inserted first
    a.place(buy("u1", "w1", "c1", 7), t("10:00", 1))
    a.on_tick(PriceTick("TCS", 3900.0, t("10:00", 2)))
    b = reloaded(a, ids.copy(), config, clock)
    for ex in (a, b):
        ex.on_tick(PriceTick("TCS", 3901.0, t("15:09", 59)))
        ex.on_time(t("15:10"))
        ex.on_tick(PriceTick("TCS", 3902.0, t("15:10", 2)))
    assert state_to_dict(b.state) == state_to_dict(a.state)
    squareoffs = sorted((o.seq, o.wallet_id) for o in a.state.orders.values() if o.square_off)
    assert [w for _, w in squareoffs] == ["w1", "w2"]  # by (wallet_id, symbol), not dict order


def test_round_trip_same_instant_orders(config, clock):
    ids = Ids()
    a = Exchange(config, clock, ids)
    a.open_wallet("u1", 1000000, t("09:00"))
    a.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    for i in range(8):  # o1..o8, rejected: ids reach o9, o10 ('o10' < 'o9' as strings)
        a.place(buy("u1", "w1", f"x{i}", 1, symbol="ZZZ"), t("10:00", 1))
    a.place(buy("u1", "w1", "c9", 1), t("10:00", 1))
    a.place(buy("u1", "w1", "c10", 5), t("10:00", 1))
    b = reloaded(a, ids.copy(), config, clock)
    for ex in (a, b):
        ex.on_tick(PriceTick("TCS", 3900.0, t("10:00", 2)))
        ex.on_tick(PriceTick("TCS", 3950.0, t("10:00", 4)))
    assert state_to_dict(b.state) == state_to_dict(a.state)
    assert [lot.qty for lot in a.state.positions[("w1", "TCS")].lots] == [1, 5]


# ---- seeded mini-fuzz ---------------------------------------------------------------------

def _events(seed: int) -> list:
    r = random.Random(seed)
    px = {"HAL": 4200.0, "INFY": 1500.0, "TCS": 3900.0}
    events = [("open", u, t("09:00")) for u in ("u1", "u2", "u3")]
    now, n = t("09:15"), 0
    while now < t("15:35"):
        now += dt.timedelta(seconds=r.choice([1, 2, 5, 30, 120]))
        x = r.random()
        if x < 0.5:
            s = r.choice(SYMBOLS)
            px[s] = max(1.0, round(px[s] + r.choice([-1, -0.5, -0.05, 0, 0.05, 0.5, 1]), 2))
            events.append(("tick", PriceTick(s, px[s], now)))
        elif x < 0.75:
            n += 1
            u = r.choice(["u1", "u2", "u3"])
            s, side = r.choice(SYMBOLS), r.choice(["BUY", "SELL"])
            typ = r.choice(["MARKET", "LIMIT", "SL", "SL-M"])
            off = round(r.randint(1, 40) * 0.05, 2)
            sign = 1 if side == "BUY" else -1
            limit = trigger = None
            if typ == "LIMIT":
                limit = round(px[s] - sign * off, 2)
            if typ in ("SL", "SL-M"):
                trigger = round(px[s] + sign * off, 2)
            if typ == "SL":
                limit = round(trigger + sign * 0.5, 2)
            # Same-instant orders on purpose (several per `now`), some for another wallet.
            w = "w" + (u[1:] if r.random() > 0.1 else r.choice("123"))
            events.append(("place", OrderRequest(
                u, w, f"c{n}", s, Side(side), Product(r.choice(["MIS", "CNC"])),
                OrderType(typ), r.choice([1, 2, 5]), limit, trigger), now))
        elif x < 0.8:
            events.append(("cancel", f"o{r.randint(1, n + 2)}", r.choice(["u1", "u2"]), now))
        elif x < 0.97:
            events.append(("time", now))
        elif now < t("15:00"):
            start, end = now, (now + dt.timedelta(minutes=r.choice([3, 20]))).replace(second=0)
            bars, m = {}, start.replace(second=0) + dt.timedelta(minutes=1)
            for s in SYMBOLS:
                out, p, mm = [], px[s], m
                while mm + dt.timedelta(minutes=1) <= end:
                    c = max(1.0, round(round((p + r.uniform(-3, 3)) / 0.05) * 0.05, 2))
                    out.append(Bar(mm, p, max(p, c) + 0.5, max(0.05, min(p, c) - 0.5), c, 1))
                    p, mm = c, mm + dt.timedelta(minutes=1)
                bars[s], px[s] = out, p
            events.append(("catch_up", bars, start, end))
            now = end
    return events


def _apply(ex, e):
    kind = e[0]
    if kind == "open":
        ch = ex.open_wallet(e[1], 200000, e[2])
    elif kind == "tick":
        ch = ex.on_tick(e[1])
    elif kind == "place":
        ch = ex.place(e[1], e[2])
    elif kind == "cancel":
        ch = ex.cancel(e[1], e[2], e[3])
    elif kind == "time":
        ch = ex.on_time(e[1])
    else:
        ch = ex.catch_up_many(e[1], e[2], e[3])
    return ch


@pytest.mark.parametrize("seed", range(200))
def test_round_trip_fuzz(seed, config, clock):
    events = _events(seed)
    r = random.Random(-seed)
    cuts = sorted(r.sample(range(len(events)), 2))
    ids = Ids()
    a = Exchange(config, clock, ids)
    b = b_ids = None
    for i, e in enumerate(events):
        if i in cuts:
            src, src_ids = (a, ids) if b is None else (b, b_ids)
            b_ids = src_ids.copy()
            b = reloaded(src, b_ids, config, clock)
        ra = _apply(a, e)
        if b is not None:
            assert _apply(b, e) == ra, (seed, i, e[0])
    assert state_to_dict(b.state) == state_to_dict(a.state)


# ---- ids at the API boundary --------------------------------------------------------------

BAD_IDS = [None, 7, ["x"], "", "a|b", "u\ud800"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_open_wallet_rejects_bad_user_id(bad, config, clock, ids):
    ex = Exchange(config, clock, ids)
    with pytest.raises(ValueError, match="user_id"):
        ex.open_wallet(bad, 1000, t("09:00"))
    assert ex.state == Exchange(config, clock, ids).state


@pytest.mark.parametrize("field", ["user_id", "wallet_id", "client_order_id", "symbol"])
@pytest.mark.parametrize("bad", BAD_IDS)
def test_place_rejects_bad_ids_and_stores_nothing(field, bad, config, clock, ids):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 100000, t("09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    before = copy.deepcopy(ex.state)
    fields = {"user_id": "u1", "wallet_id": "w1", "client_order_id": "c1", "symbol": "TCS",
              field: bad}
    req = OrderRequest(fields["user_id"], fields["wallet_id"], fields["client_order_id"],
                       fields["symbol"], Side.BUY, Product.CNC, OrderType.MARKET, 1)
    with pytest.raises(ValueError, match=field):
        ex.place(req, t("10:00", 1))
    assert ex.state == before


@pytest.mark.parametrize("symbol", ["M|M", "", 5])
def test_config_rejects_bad_universe_symbol(symbol):
    with pytest.raises(ValueError, match="universe"):
        ExchangeConfig(frozenset({"TCS", symbol}))


# ---- state_from_dict rejects inconsistent states ------------------------------------------

@pytest.fixture
def saved(config, clock, ids):
    """w1 (u1): an MIS TCS position and an OPEN CNC limit buy; w2 (u2): a CNC INFY holding."""
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 100000, t("09:00"))
    ex.open_wallet("u2", 100000, t("09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    ex.on_tick(PriceTick("INFY", 1500.0, t("10:00")))
    ex.place(buy("u1", "w1", "c1", 3), t("10:00", 1))  # o1, fills
    ex.place(buy("u2", "w2", "c1", 2, symbol="INFY", product="CNC"), t("10:00", 1))  # o2
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00", 2)))
    ex.on_tick(PriceTick("INFY", 1500.0, t("10:00", 2)))
    ex.place(OrderRequest("u1", "w1", "c2", "TCS", Side.BUY, Product.CNC, OrderType.LIMIT, 2,
                          3800.0), t("10:00", 3))  # o3, OPEN
    ex.place(OrderRequest("u1", "w1", "c3", "TCS", Side.SELL, Product.MIS, OrderType.LIMIT, 1,
                          4000.0), t("10:00", 4))  # o4, OPEN SELL
    d = state_to_dict(ex.state)
    state_from_dict(copy.deepcopy(d))  # the untouched state loads
    return d


def rec(d, table, key):
    """The record in `table` whose key is `key` (id, symbol, or (wallet_id, symbol))."""
    for r in d[table]:
        k = r.get("id") or ((r["wallet_id"], r["symbol"]) if "wallet_id" in r and "lots" in r
                            else r.get("symbol"))
        if k == key:
            return r
    raise KeyError(key)


def _set(table, key, field, value):
    return lambda d: rec(d, table, key).__setitem__(field, value)


def _lot(field, value):
    return lambda d: rec(d, "positions", ("w1", "TCS"))["lots"][0].__setitem__(field, value)


def _rename_wallet(old, new):
    def mutate(d):
        rec(d, "wallets", old)["id"] = new
        for table in ("orders", "positions", "holdings"):
            for r in d[table]:
                if r["wallet_id"] == old:
                    r["wallet_id"] = new
    return mutate


TAMPER = {
    # references and owners
    "order for a missing wallet": _set("orders", "o3", "wallet_id", "w9"),
    "order user is not the wallet's": _set("orders", "o3", "user_id", "u2"),
    "position for a missing wallet": _set("positions", ("w1", "TCS"), "wallet_id", "w9"),
    "position user is not the wallet's": _set("positions", ("w1", "TCS"), "user_id", "u2"),
    "holding user is not the wallet's": _set("holdings", ("w2", "INFY"), "user_id", "u1"),
    # '|' in a key part
    "'|' in a position symbol": _set("positions", ("w1", "TCS"), "symbol", "T|CS"),
    "'|' in a wallet id": _rename_wallet("w1", "w|1"),
    "'|' in a tick symbol": _set("last_ticks", "TCS", "symbol", "T|CS"),
    # enums
    "unknown status": _set("orders", "o3", "status", "PENDING"),
    "lower-case side": _set("orders", "o3", "side", "buy"),
    "OPEN order without a type": _set("orders", "o3", "type", None),
    "OPEN order without a symbol": _set("orders", "o3", "symbol", None),
    # money
    "negative cash": _set("wallets", "w2", "cash", -5.0),
    "NaN tick price": _set("last_ticks", "TCS", "ltp", float("nan")),
    "infinite lot price": _lot("price", float("inf")),
    "negative order blocked cash": _set("orders", "o3", "blocked_cash", -1.0),
    "OPEN SELL blocking cash": _set("orders", "o4", "blocked_cash", 5.0),
    # prices by type (what _validate requires)
    "OPEN LIMIT without a limit": _set("orders", "o3", "limit_price", None),
    "OPEN SL without a trigger": lambda d: rec(d, "orders", "o3").update(type="SL"),
    "OPEN SL-M without a trigger": lambda d: rec(d, "orders", "o3").update(
        type="SL-M", limit_price=None),
    "LIMIT with a trigger": _set("orders", "o3", "trigger_price", 3700.0),
    "MARKET with a limit": _set("orders", "o1", "limit_price", 3900.0),
    "LIMIT price 0": _set("orders", "o4", "limit_price", 0.0),
    "user order above MAX_QTY": _set("orders", "o4", "qty", 10_000_001),
    # lots
    "lot qty 0": _lot("qty", 0),
    "lot qty negative": _lot("qty", -3),
    "empty lot list": lambda d: rec(d, "positions", ("w1", "TCS")).__setitem__("lots", []),
    # blocked cash
    "FILLED order still blocking cash": _set("orders", "o1", "blocked_cash", 10.0),
    "wallet blocked != open buys": _set("wallets", "w1", "blocked_cash", 0.0),
    # days
    "latest_day not a date": lambda d: d.__setitem__("latest_day", "zzz"),
    "closed day not ISO": lambda d: d.__setitem__("closed_days", ["2026-12-8"]),
    "squared-off day not a date": lambda d: d.__setitem__("squared_off_days", ["nope"]),
    # seq
    "order_seq not above every seq": lambda d: d.__setitem__("order_seq", 2),
    "duplicate seq": _set("orders", "o3", "seq", 0),
    # save format version
    "version missing": lambda d: d.pop("version"),
    "version 2 (newer engine)": lambda d: d.__setitem__("version", 2),
    "version 0": lambda d: d.__setitem__("version", 0),
    "version as a string": lambda d: d.__setitem__("version", "1"),
    "version as a bool": lambda d: d.__setitem__("version", True),
    "version as a float": lambda d: d.__setitem__("version", 1.0),
    "version None": lambda d: d.__setitem__("version", None),
    # huge ints
    "huge int price": _set("last_ticks", "TCS", "ltp", 10 ** 400),
    "huge int qty": _set("orders", "o3", "qty", 10 ** 400),
    "huge int lot qty": _lot("qty", 10 ** 30),
}


@pytest.mark.parametrize("case", sorted(TAMPER))
def test_state_from_dict_rejects_tampered_state(case, saved):
    TAMPER[case](saved)
    with pytest.raises(ValueError):
        state_from_dict(saved)


def test_state_from_dict_rejects_duplicate_and_non_dict(saved):
    dup = copy.deepcopy(saved)
    dup["orders"].append(copy.deepcopy(dup["orders"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        state_from_dict(dup)
    for bad in (None, [], "state", 5):
        with pytest.raises(ValueError):
            state_from_dict(bad)


def test_rejected_order_for_another_wallet_round_trips(config, clock, ids):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 100000, t("09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    o = ex.place(buy("u2", "w1", "c1", 1), t("10:00", 1)).result
    assert o.status == Status.REJECTED and o.reject_reason == "Not your wallet"
    assert state_from_dict(state_to_dict(ex.state)) == ex.state


# ---- fix round 2: states the engine reaches must load ------------------------------------

PENNY = ExchangeConfig(frozenset({"PENNY"}))


def _two_max_buys(clock):
    """Two MIS buys of MAX_QTY each (each within the entry limit): a 20,000,000 position."""
    ids = Ids()
    ex = Exchange(PENNY, clock, ids)
    ex.open_wallet("u1", 1_000_000_000, t("09:00"))
    ex.on_tick(PriceTick("PENNY", 0.05, t("10:00")))
    for i in range(2):
        o = ex.place(OrderRequest("u1", "w1", f"c{i}", "PENNY", Side.BUY, Product.MIS,
                                  OrderType.MARKET, 10_000_000), t("10:00", 1 + i)).result
        assert o.status == Status.OPEN
    ex.on_tick(PriceTick("PENNY", 0.05, t("10:00", 5)))
    assert ex.state.positions[("w1", "PENNY")].qty == 20_000_000
    return ex, ids


def _round_trips(ex, ids, config, clock):
    """The state saves, loads, and the loaded engine saves the same state."""
    b = reloaded(ex, ids.copy(), config, clock)
    assert state_to_dict(b.state) == state_to_dict(ex.state)


@pytest.mark.parametrize("how", ["on_time", "catch_up", "next_day"])
def test_square_off_above_max_qty_round_trips(how, clock):
    ex, ids = _two_max_buys(clock)
    if how == "on_time":
        ex.on_time(t("15:10"))  # queues one square-off for the whole position
        _round_trips(ex, ids, PENNY, clock)
        ex.on_tick(PriceTick("PENNY", 0.05, t("15:10", 2)))
    elif how == "catch_up":
        bar_ = Bar(t("15:10"), 0.05, 0.05, 0.05, 0.05, 1)
        ex.catch_up_many({"PENNY": [bar_]}, t("15:09"), t("15:11"))
    else:  # the day is closed by the next day's first call
        ex.on_tick(PriceTick("PENNY", 0.05, ist("2026-12-09 09:15")))
    [sq] = [o for o in ex.state.orders.values() if o.square_off]
    assert sq.qty == 20_000_000 and sq.status == Status.FILLED
    assert ex.state.positions == {}
    _round_trips(ex, ids, PENNY, clock)


def test_open_orders_of_every_type_round_trip_through_cancel(config, clock):
    """Every order type, OPEN, saved and loaded; a SELL is cancelled and the state reloads."""
    ids = Ids()
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 1000000, t("09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    ex.place(buy("u1", "w1", "c0", 10), t("10:00", 1))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00", 2)))
    reqs = [("c1", Side.BUY, OrderType.LIMIT, 3800.0, None),
            ("c2", Side.BUY, OrderType.SL, 4001.0, 4000.0),
            ("c3", Side.BUY, OrderType.SLM, None, 4000.0),
            ("c4", Side.SELL, OrderType.LIMIT, 4000.0, None),
            ("c5", Side.SELL, OrderType.SL, 3799.0, 3800.0),
            ("c6", Side.SELL, OrderType.SLM, None, 3800.0)]
    for cid, side, typ, limit, trigger in reqs:
        o = ex.place(OrderRequest("u1", "w1", cid, "TCS", side, Product.MIS, typ, 1, limit,
                                  trigger), t("10:00", 3)).result
        assert o.status == Status.OPEN, cid
    _round_trips(ex, ids, config, clock)
    sell = next(o for o in ex.state.orders.values() if o.client_order_id == "c4")
    ex.cancel(sell.id, "u1", t("10:00", 4))
    ex.on_tick(PriceTick("TCS", 3901.0, t("10:00", 6)))
    _round_trips(ex, ids, config, clock)


# ---- fix round 3: square_off orders must be real system orders ----------------------------

SO_ID = "squareoff-2026-12-08-TCS-w1"

FORGED_SQUAREOFF = {
    "OPEN CNC BUY LIMIT marked square_off, qty 2e7": lambda d: rec(d, "orders", "o3").update(
        square_off=True, qty=20_000_000),
    "OPEN MIS BUY marked square_off, qty 2e7": lambda d: rec(d, "orders", "o3").update(
        square_off=True, qty=20_000_000, product="MIS"),
    "OPEN BUY marked square_off with a system client id": lambda d: rec(d, "orders", "o3").update(
        square_off=True, qty=20_000_000, client_order_id=SO_ID),
    "FILLED MIS BUY marked square_off": lambda d: rec(d, "orders", "o1").update(
        square_off=True, client_order_id=SO_ID),
    "square_off SELL LIMIT": lambda d: rec(d, "orders", "o4").update(
        square_off=True, client_order_id=SO_ID),
    "square_off CNC SELL MARKET": lambda d: rec(d, "orders", "o4").update(
        square_off=True, client_order_id=SO_ID, product="CNC", type="MARKET",
        limit_price=None),
    "square_off without a system client id": lambda d: rec(d, "orders", "o4").update(
        square_off=True, type="MARKET", limit_price=None),
    "user OPEN order with a system client id": _set("orders", "o4", "client_order_id", SO_ID),
}


@pytest.mark.parametrize("case", sorted(FORGED_SQUAREOFF))
def test_state_from_dict_rejects_forged_square_off(case, saved):
    FORGED_SQUAREOFF[case](saved)
    with pytest.raises(ValueError, match="square"):
        state_from_dict(saved)


def test_rejected_user_order_with_system_client_id_round_trips(config, clock, ids):
    ex = Exchange(config, clock, ids)
    ex.open_wallet("u1", 100000, t("09:00"))
    ex.on_tick(PriceTick("TCS", 3900.0, t("10:00")))
    o = ex.place(buy("u1", "w1", SO_ID, 1), t("10:00", 1)).result
    assert o.status == Status.REJECTED and o.square_off is False
    assert state_from_dict(state_to_dict(ex.state)) == ex.state


def test_saved_state_carries_format_version_1(saved):
    from backend.exchange.serialize import FORMAT_VERSION
    assert FORMAT_VERSION == 1 and saved["version"] == 1
    assert json.loads(json.dumps(saved))["version"] == 1


def test_version_error_names_the_version(saved):
    saved["version"] = 7
    with pytest.raises(ValueError, match="unsupported save format version 7"):
        state_from_dict(saved)
