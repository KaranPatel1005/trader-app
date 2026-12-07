"""Save and restore the exchange state as JSON-safe dicts (Plan 2 restarts the engine from them).

state_to_dict covers every ExchangeState field and every nested field. Sets become sorted
lists and every dict has sorted keys; datetimes become ISO strings with their offset; enums
become their values; (wallet, symbol) keys become "wallet|symbol". The output passes
json.dumps(allow_nan=False).

state_from_dict checks the whole input and raises ValueError for a missing or unknown key, a
wrong type, a non-finite number, a naive datetime or a key that does not match its object. It
builds new objects and returns only when everything checked, so it never returns a half state.
Datetimes come back IST-aware.
"""
from __future__ import annotations

import math
from dataclasses import fields
from datetime import datetime

from engine.nsecore import IST

from backend.exchange.models import (
    ExchangeState, Holding, Lot, Order, OrderType, Position, PriceTick, Product, Side, Status,
    Wallet,
)

_SEP = "|"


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
    return v


def _float_enc(v, where):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        _fail(where, f"expected a number, got {type(v).__name__}")
    if not math.isfinite(v):
        _fail(where, "expected a finite number")
    return float(v)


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
FLOAT = (_float_enc, _float_enc)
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
OPT_FLOAT = _optional(FLOAT)

LOT = _record(Lot, {"qty": INT, "price": FLOAT, "charges": FLOAT, "at": DT})
_HELD = {"wallet_id": STR, "user_id": STR, "symbol": STR, "lots": _list(LOT)}
POSITION = _record(Position, _HELD)
HOLDING = _record(Holding, _HELD)
WALLET = _record(Wallet, {"id": STR, "user_id": STR, "start_amount": FLOAT, "cash": FLOAT,
                          "blocked_cash": FLOAT})
TICK = _record(PriceTick, {"symbol": STR, "ltp": FLOAT, "at": DT})
ORDER = _record(Order, {
    "id": STR, "user_id": STR, "wallet_id": STR, "client_order_id": STR,
    "symbol": OPT_STR,  # None on an order rejected for an unknown symbol
    "side": _optional(_enum(Side)), "product": _optional(_enum(Product)),
    "type": _optional(_enum(OrderType)),  # None on an order rejected "Invalid order"
    "qty": INT, "limit_price": OPT_FLOAT, "trigger_price": OPT_FLOAT,
    "status": _enum(Status), "placed_at": DT, "updated_at": DT, "triggered": BOOL,
    "blocked_cash": FLOAT, "reject_reason": OPT_STR, "square_off": BOOL,
})


# ---- maps and sets -----------------------------------------------------------------------

def _pair_key(key, where) -> str:
    if not (isinstance(key, tuple) and len(key) == 2):
        _fail(where, f"expected a (wallet, symbol) key, got {key!r}")
    for part in key:
        _str_enc(part, where)
        if _SEP in part:
            _fail(where, f"wallet id or symbol contains {_SEP!r}: {part!r}")
    return _SEP.join(key)


def _map_enc(kind, key_enc=_str_enc):
    def enc(v, where):
        if not isinstance(v, dict):
            _fail(where, "expected a dict")
        out = {key_enc(k, where): kind[0](x, f"{where}[{k!r}]") for k, x in v.items()}
        return {k: out[k] for k in sorted(out)}
    return enc


def _map_dec(kind, where_key, v, where, pair=False):
    """Decode a map whose values carry their own key (`where_key(obj)`)."""
    if not isinstance(v, dict):
        _fail(where, "expected an object")
    out = {}
    for k, x in v.items():
        obj = kind[1](x, f"{where}[{k!r}]")
        key = where_key(obj)
        if (_SEP.join(key) if pair else key) != k:
            _fail(where, f"key {k!r} does not match its entry")
        out[key] = obj
    return out


def _days_enc(v, where):
    if not isinstance(v, (set, frozenset)):
        _fail(where, "expected a set")
    return sorted(_str_enc(x, where) for x in v)


def _days_dec(v, where):
    return set(_list(STR)[1](v, where))


def _pos_key(p):
    return (p.wallet_id, p.symbol)


_STATE_FIELDS = {f.name for f in fields(ExchangeState)}
_ENCODE = {
    "wallets": _map_enc(WALLET),
    "orders": _map_enc(ORDER),
    "positions": _map_enc(POSITION, _pair_key),
    "holdings": _map_enc(HOLDING, _pair_key),
    "last_ticks": _map_enc(TICK),
    "squared_off_days": _days_enc,
    "closed_days": _days_enc,
    "latest_day": OPT_STR[0],
}
_DECODE = {
    "wallets": lambda v, w: _map_dec(WALLET, lambda o: o.id, v, w),
    "orders": lambda v, w: _map_dec(ORDER, lambda o: o.id, v, w),
    "positions": lambda v, w: _map_dec(POSITION, _pos_key, v, w, pair=True),
    "holdings": lambda v, w: _map_dec(HOLDING, _pos_key, v, w, pair=True),
    "last_ticks": lambda v, w: _map_dec(TICK, lambda o: o.symbol, v, w),
    "squared_off_days": _days_dec,
    "closed_days": _days_dec,
    "latest_day": OPT_STR[1],
}
if set(_ENCODE) != _STATE_FIELDS or set(_DECODE) != _STATE_FIELDS:
    raise TypeError("serialize does not cover every ExchangeState field")


def state_to_dict(state: ExchangeState) -> dict:
    """The whole state as a JSON-safe dict. Raises ValueError for a value it cannot represent
    (e.g. a wallet id or symbol containing "|", a non-finite number, a naive datetime)."""
    return {name: _ENCODE[name](getattr(state, name), name) for name in sorted(_ENCODE)}


def state_from_dict(d: dict) -> ExchangeState:
    """The state saved by state_to_dict. Raises ValueError for any invalid input."""
    _keys(d, _STATE_FIELDS, "state")
    return ExchangeState(**{name: _DECODE[name](d[name], name) for name in _DECODE})
