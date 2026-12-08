"""Save and restore the exchange state as JSON-safe dicts (Plan 2 restarts the engine from them).

state_to_dict covers every ExchangeState field and every nested field, plus a top-level
"version" (FORMAT_VERSION) that state_from_dict requires. The state's maps
(wallets, orders, positions, holdings, last_ticks) become lists of records in the dict's
insertion order, so a restored state iterates exactly like the saved one; sets become sorted
lists; record keys are sorted; datetimes become ISO strings with their offset; enums become
their values. The output passes json.dumps(allow_nan=False). It raises ValueError for a value
it cannot represent: a wrong type, a negative or non-finite amount, a naive datetime, a map key
that does not match its record, or a wallet id or symbol containing "|".

state_from_dict first checks "version" and runs any migration (_migrate), then checks the
shape (missing or unknown keys, types, finite non-negative money,
bounded ints, offset-carrying datetimes) and then the meaning (see _check_state), and raises
ValueError on any failure. It builds new objects and returns only when everything checked, so
it never returns a half state. Datetimes come back IST-aware.
"""
from __future__ import annotations

import math
from dataclasses import fields
from datetime import date, datetime

from engine.core import IST

from backend.exchange.exchange import MAX_QTY, SQUAREOFF_PREFIX
from backend.exchange.models import (
    ExchangeState, Holding, Lot, Order, OrderType, Position, PriceTick, Product, Side, Status,
    Wallet,
)

_SEP = "|"
_MAX_INT = 2 ** 53  # the largest integer every JSON reader keeps exactly


def _fail(where: str, what: str):
    raise ValueError(f"{where}: {what}")


# ---- field kinds: (encode, decode), each taking (value, where) ----------------------------

def _str_enc(v, where):
    if not isinstance(v, str):
        _fail(where, f"expected a string, got {type(v).__name__}")
    return v


def _int_enc(v, where):
    if isinstance(v, bool) or not isinstance(v, int):
        _fail(where, f"expected an integer, got {type(v).__name__}")
    if abs(v) > _MAX_INT:
        _fail(where, "integer out of range")
    return v


def _money_enc(v, where):
    """Every amount and price in the state: a finite number >= 0, stored as float."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        _fail(where, f"expected a number, got {type(v).__name__}")
    try:
        v = float(v)
    except OverflowError:
        _fail(where, "number out of range")
    if not math.isfinite(v) or v < 0:
        _fail(where, "expected a finite number >= 0")
    return v


def _bool_enc(v, where):
    if not isinstance(v, bool):
        _fail(where, f"expected true or false, got {type(v).__name__}")
    return v


def _dt_enc(v, where):
    if not isinstance(v, datetime) or v.utcoffset() is None:
        _fail(where, "expected a timezone-aware datetime")
    return v.isoformat()


def _dt_dec(v, where):
    if not isinstance(v, str):
        _fail(where, "expected an ISO datetime string")
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        _fail(where, f"not an ISO datetime: {v!r}")
    if t.utcoffset() is None:
        _fail(where, "datetime has no offset")
    return t.astimezone(IST)


STR = (_str_enc, _str_enc)
INT = (_int_enc, _int_enc)
MONEY = (_money_enc, _money_enc)
BOOL = (_bool_enc, _bool_enc)
DT = (_dt_enc, _dt_dec)


def _enum(cls):
    def enc(v, where):
        if not isinstance(v, cls):
            _fail(where, f"expected a {cls.__name__}")
        return v.value

    def dec(v, where):
        if not isinstance(v, str):
            _fail(where, f"expected a {cls.__name__} value")
        try:
            return cls(v)
        except ValueError:
            _fail(where, f"not a {cls.__name__}: {v!r}")
    return enc, dec


def _optional(kind):
    enc, dec = kind
    return (lambda v, where: None if v is None else enc(v, where),
            lambda v, where: None if v is None else dec(v, where))


def _list(kind):
    enc, dec = kind

    def check(v, where):
        if not isinstance(v, list):
            _fail(where, "expected a list")

    def enc_list(v, where):
        check(v, where)
        return [enc(x, f"{where}[{i}]") for i, x in enumerate(v)]

    def dec_list(v, where):
        check(v, where)
        return [dec(x, f"{where}[{i}]") for i, x in enumerate(v)]
    return enc_list, dec_list


def _keys(v, expected: set, where: str):
    if not isinstance(v, dict):
        _fail(where, "expected an object")
    missing, unknown = expected - set(v), set(v) - expected
    if missing:
        _fail(where, f"missing keys {sorted(missing)}")
    if unknown:
        _fail(where, f"unknown keys {sorted(unknown, key=str)}")


def _record(cls, schema: dict):
    """A dataclass as an object with exactly the dataclass's fields (checked at import)."""
    if set(schema) != {f.name for f in fields(cls)}:
        raise TypeError(f"serialize schema for {cls.__name__} does not match its fields")

    def enc(obj, where):
        if not isinstance(obj, cls):
            _fail(where, f"expected a {cls.__name__}")
        return {name: schema[name][0](getattr(obj, name), f"{where}.{name}")
                for name in sorted(schema)}

    def dec(v, where):
        _keys(v, set(schema), where)
        return cls(**{name: schema[name][1](v[name], f"{where}.{name}") for name in schema})
    return enc, dec


OPT_STR = _optional(STR)
OPT_MONEY = _optional(MONEY)

_LOT = _record(Lot, {"qty": INT, "price": MONEY, "charges": MONEY, "at": DT,
                    "buy_fill_id": STR})


def _lot_dec(v, where):
    """buy_fill_id is optional on read, defaulting to "" (Lot's own default, meaning "no
    linked buy fill"), so a snapshot written without the key still loads; it is only used to
    fill trades.buy_fill_id when the lot is sold. A missing key needs no format version
    bump because the default is safe."""
    if isinstance(v, dict) and "buy_fill_id" not in v:
        v = {**v, "buy_fill_id": ""}
    return _LOT[1](v, where)


LOT = (_LOT[0], _lot_dec)
_HELD = {"wallet_id": STR, "user_id": STR, "symbol": STR, "lots": _list(LOT)}
POSITION = _record(Position, _HELD)
HOLDING = _record(Holding, _HELD)
WALLET = _record(Wallet, {"id": STR, "user_id": STR, "start_amount": MONEY, "cash": MONEY,
                          "blocked_cash": MONEY})
TICK = _record(PriceTick, {"symbol": STR, "ltp": MONEY, "at": DT})
ORDER = _record(Order, {
    "id": STR, "user_id": STR, "wallet_id": STR, "client_order_id": STR,
    "symbol": OPT_STR,  # None on an order rejected for an unknown symbol
    "side": _optional(_enum(Side)), "product": _optional(_enum(Product)),
    "type": _optional(_enum(OrderType)),  # None on an order rejected "Invalid order"
    "qty": INT, "limit_price": OPT_MONEY, "trigger_price": OPT_MONEY,
    "status": _enum(Status), "placed_at": DT, "updated_at": DT, "triggered": BOOL,
    "blocked_cash": MONEY, "reject_reason": OPT_STR, "square_off": BOOL, "seq": INT,
})


# ---- maps as lists, sets, days -------------------------------------------------------------

def _key_part(v, where) -> str:
    """A wallet id or symbol: a non-empty string without "|"."""
    if not isinstance(v, str) or not v or _SEP in v:
        _fail(where, f"expected a non-empty string without {_SEP!r}, got {v!r}")
    return v


def _wallet_key(w, where):
    return _key_part(w.id, f"{where}.id")


def _order_id(o, where):
    return o.id


def _held_key(p, where):
    return (_key_part(p.wallet_id, f"{where}.wallet_id"), _key_part(p.symbol, f"{where}.symbol"))


def _tick_key(t, where):
    return _key_part(t.symbol, f"{where}.symbol")


def _table(kind, key):
    """A dict whose values carry their own key, as a list of records in insertion order."""
    enc, dec = kind

    def enc_table(v, where):
        if not isinstance(v, dict):
            _fail(where, "expected a dict")
        out = []
        for k, x in v.items():
            at = f"{where}[{k!r}]"
            record = enc(x, at)
            if key(x, at) != k:
                _fail(at, "key does not match its record")
            out.append(record)
        return out

    def dec_table(v, where):
        if not isinstance(v, list):
            _fail(where, "expected a list")
        out = {}
        for i, x in enumerate(v):
            at = f"{where}[{i}]"
            obj = dec(x, at)
            k = key(obj, at)
            if k in out:
                _fail(at, f"duplicate key {k!r}")
            out[k] = obj
        return out
    return enc_table, dec_table


def _iso_day(v, where) -> str:
    if not isinstance(v, str):
        _fail(where, "expected an ISO date string")
    try:
        ok = date.fromisoformat(v).isoformat() == v
    except ValueError:
        ok = False
    if not ok:
        _fail(where, f"not an ISO date (YYYY-MM-DD): {v!r}")
    return v


def _days_enc(v, where):
    if not isinstance(v, (set, frozenset)):
        _fail(where, "expected a set")
    return sorted(_iso_day(x, where) for x in v)


def _days_dec(v, where):
    return set(_list((_iso_day, _iso_day))[1](v, where))


_DAY = _optional((_iso_day, _iso_day))
_DAYS = (_days_enc, _days_dec)
_STATE = {
    "wallets": _table(WALLET, _wallet_key),
    "orders": _table(ORDER, _order_id),
    "positions": _table(POSITION, _held_key),
    "holdings": _table(HOLDING, _held_key),
    "last_ticks": _table(TICK, _tick_key),
    "squared_off_days": _DAYS,
    "closed_days": _DAYS,
    "latest_day": _DAY,
    "order_seq": INT,
}
_STATE_FIELDS = {f.name for f in fields(ExchangeState)}
if set(_STATE) != _STATE_FIELDS:
    raise TypeError("serialize does not cover every ExchangeState field")


# ---- meaning ------------------------------------------------------------------------------

_NEEDS_LIMIT = (OrderType.LIMIT, OrderType.SL)
_NEEDS_TRIGGER = (OrderType.SL, OrderType.SLM)


def _check_prices(o: Order, where: str) -> None:
    """The price-by-type rules of Exchange._validate: a price the type needs is present and
    > 0 (MONEY already made it finite); a price it does not use is None."""
    for name, needed in (("limit_price", o.type in _NEEDS_LIMIT),
                         ("trigger_price", o.type in _NEEDS_TRIGGER)):
        price = getattr(o, name)
        if needed and (price is None or price <= 0):
            _fail(where, f"a {o.type.value} order needs a {name} > 0")
        if not needed and price is not None:
            _fail(where, f"a {o.type.value} order has no {name}")


def _check_squareoff(o: Order, where: str) -> None:
    """A square_off order has exactly the shape Exchange._new_squareoff builds, and only a
    system order carries the system client id prefix: place() rejects a user order using it
    (stored REJECTED, square_off False), so any other order with the prefix is forged."""
    system_id = o.client_order_id.startswith(SQUAREOFF_PREFIX)
    if o.square_off:
        if not (system_id and o.side == Side.SELL and o.product == Product.MIS
                and o.type == OrderType.MARKET and o.limit_price is None
                and o.trigger_price is None and o.blocked_cash == 0 and not o.triggered
                and o.status != Status.REJECTED):
            _fail(where, "a square_off order must be a system MIS MARKET SELL with a "
                         f"{SQUAREOFF_PREFIX!r} client id, no prices and no blocked cash")
    elif system_id and o.status != Status.REJECTED:
        _fail(where, f"only a system square-off may use a {SQUAREOFF_PREFIX!r} client id")


def _check_state(st: ExchangeState) -> None:
    """Raise ValueError unless the decoded state is one the engine could have built."""
    def owner(obj, where, same_user=True):
        wallet = st.wallets.get(obj.wallet_id)
        if wallet is None:
            _fail(where, f"unknown wallet {obj.wallet_id!r}")
        if same_user and wallet.user_id != obj.user_id:
            _fail(where, f"user {obj.user_id!r} does not own wallet {obj.wallet_id!r}")

    open_buys: dict[str, float] = {}
    seqs: set[int] = set()
    for oid, o in st.orders.items():
        where = f"orders[{oid!r}]"
        # place() stores a request for someone else's wallet, rejected "Not your wallet".
        owner(o, where, same_user=o.status != Status.REJECTED)
        if o.status != Status.REJECTED and None in (o.symbol, o.side, o.product, o.type):
            _fail(where, "only a rejected order may lack a symbol, side, product or type")
        _check_squareoff(o, where)
        # place()/modify() cap a user order at MAX_QTY. A system square-off sells a whole
        # position, a sum of buys, so only the int range of INT bounds it.
        if o.qty < (0 if o.status == Status.REJECTED else 1) or (
                not o.square_off and o.qty > MAX_QTY):
            _fail(where, f"qty out of range: {o.qty}")
        if o.status != Status.REJECTED:
            _check_prices(o, where)
        if (o.status != Status.OPEN or o.side != Side.BUY) and o.blocked_cash != 0:
            _fail(where, "only an OPEN BUY order may block cash")
        if o.status == Status.OPEN and o.side == Side.BUY:
            open_buys[o.wallet_id] = open_buys.get(o.wallet_id, 0.0) + o.blocked_cash
        if not 0 <= o.seq < st.order_seq:
            _fail(where, f"seq {o.seq} not in 0..order_seq-1 ({st.order_seq})")
        if o.seq in seqs:
            _fail(where, f"duplicate seq {o.seq}")
        seqs.add(o.seq)
    for wid, w in st.wallets.items():
        if abs(w.blocked_cash - open_buys.get(wid, 0.0)) > 0.01:
            _fail(f"wallets[{wid!r}]", f"blocked_cash {w.blocked_cash} != open buy orders' "
                                       f"{round(open_buys.get(wid, 0.0), 2)}")
    for name in ("positions", "holdings"):
        for k, held in getattr(st, name).items():
            where = f"{name}[{k!r}]"
            owner(held, where)
            if not held.lots:
                _fail(where, "no lots")
            for i, lot in enumerate(held.lots):
                if not 1 <= lot.qty <= MAX_QTY:
                    _fail(f"{where}.lots[{i}]", f"qty out of range: {lot.qty}")


# ---- version ------------------------------------------------------------------------------

# The save format written by state_to_dict. Bump it whenever the dict's shape changes, and add
# a step to _migrate that turns the previous version's dict into the new one.
FORMAT_VERSION = 1
_VERSION_KEY = "version"
if _VERSION_KEY in _STATE:
    raise TypeError(f"an ExchangeState field may not be called {_VERSION_KEY!r}")


def _migrate(d: dict) -> dict:
    """Bring a saved dict of any supported version up to FORMAT_VERSION; raise ValueError for
    a missing or unknown version. Returns a dict without the version key.

    Migration hook: when FORMAT_VERSION becomes 2, add
        if version == 1:
            d, version = _v1_to_v2(d), 2
    before the final check (each step a pure dict -> dict function, oldest first)."""
    if not isinstance(d, dict):
        _fail("state", "expected an object")
    if _VERSION_KEY not in d:
        _fail("state", f"missing {_VERSION_KEY!r}")
    version = d[_VERSION_KEY]
    if isinstance(version, bool) or not isinstance(version, int):
        _fail("state", f"{_VERSION_KEY} must be an integer, got {version!r}")
    d = {k: v for k, v in d.items() if k != _VERSION_KEY}
    # (migration steps go here, oldest first)
    if version != FORMAT_VERSION:
        _fail("state", f"unsupported save format version {version} "
                       f"(this engine reads {FORMAT_VERSION})")
    return d


# ---- public -------------------------------------------------------------------------------

def state_to_dict(state: ExchangeState) -> dict:
    """The whole state as a JSON-safe dict (see the module docstring)."""
    out = {name: _STATE[name][0](getattr(state, name), name) for name in sorted(_STATE)}
    out[_VERSION_KEY] = FORMAT_VERSION
    return dict(sorted(out.items()))


def state_from_dict(d: dict) -> ExchangeState:
    """The state saved by state_to_dict. Raises ValueError for any invalid input, including a
    missing or unsupported "version"."""
    d = _migrate(d)
    _keys(d, _STATE_FIELDS, "state")
    state = ExchangeState(**{name: _STATE[name][1](d[name], name) for name in _STATE})
    _check_state(state)
    return state
