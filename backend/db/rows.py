"""Turn engine Changes into plain row dicts for the database store.

Rows are copies: enums become their `.value`, nested dicts are copied, datetimes stay datetimes.
Nothing here holds a live engine object, which the next engine call would mutate.
"""
from dataclasses import dataclass, field
from enum import Enum

from backend.exchange import Changes, ExchangeState


def _plain(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


@dataclass
class RowSet:
    orders: list[dict] = field(default_factory=list)
    fills: list[dict] = field(default_factory=list)
    wallets: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    positions_upsert: list[dict] = field(default_factory=list)
    holdings_upsert: list[dict] = field(default_factory=list)
    positions_delete: list[tuple[str, str]] = field(default_factory=list)  # (wallet_id, symbol)
    holdings_delete: list[tuple[str, str]] = field(default_factory=list)


_ORDER_FIELDS = ("id", "client_order_id", "user_id", "wallet_id", "symbol", "side", "product",
                 "type", "qty", "limit_price", "trigger_price", "status", "reject_reason",
                 "triggered", "blocked_cash", "square_off", "seq", "placed_at", "updated_at")


def _order_row(o) -> dict:
    return {name: _plain(getattr(o, name)) for name in _ORDER_FIELDS}


def _fill_row(f) -> dict:
    return {"id": f.id, "order_id": f.order_id, "user_id": f.user_id, "wallet_id": f.wallet_id,
            "symbol": f.symbol, "side": _plain(f.side), "product": _plain(f.product),
            "qty": f.qty, "price": f.price, "ltp_at_fill": f.ltp, "charges": _plain(f.charges),
            "source": f.source, "filled_at": f.at}


def _wallet_row(w) -> dict:
    return {"id": w.id, "user_id": w.user_id, "start_amount": w.start_amount, "cash": w.cash,
            "blocked_cash": w.blocked_cash}


def _trade_row(t) -> dict:
    return {"id": t.id, "user_id": t.user_id, "wallet_id": t.wallet_id, "symbol": t.symbol,
            "product": _plain(t.product), "qty": t.qty, "buy_price": t.buy_price,
            "sell_price": t.sell_price, "buy_charges": t.buy_charges,
            "sell_charges": t.sell_charges,
            "charges": {"buy": t.buy_charges, "sell": t.sell_charges,
                        "total": round(t.buy_charges + t.sell_charges, 2)},
            "gross": t.gross, "net": t.net, "sell_fill_id": t.sell_fill_id,
            "buy_fill_id": t.buy_fill_id, "opened_at": t.opened_at, "closed_at": t.closed_at}


def _book_row(item) -> dict:
    return {"wallet_id": item.wallet_id, "user_id": item.user_id, "symbol": item.symbol,
            "qty": item.qty, "avg_price": round(item.avg_price, 4)}


def rows_from_changes(changes: Changes, state: ExchangeState) -> RowSet:
    """Rows for everything in `changes`. A position or holding is deleted when its key is
    missing from `state`, and upserted from the state's object otherwise (never from the
    Changes item, which may be stale if the same call reopened it)."""
    rs = RowSet(
        orders=[_order_row(o) for o in changes.orders],
        fills=[_fill_row(f) for f in changes.fills],
        wallets=[_wallet_row(w) for w in changes.wallets],
        trades=[_trade_row(t) for t in changes.trades])
    for items, book, upsert, delete in (
            (changes.positions, state.positions, rs.positions_upsert, rs.positions_delete),
            (changes.holdings, state.holdings, rs.holdings_upsert, rs.holdings_delete)):
        for item in items:
            key = (item.wallet_id, item.symbol)
            live = book.get(key)
            if live is None:
                delete.append(key)
            else:
                upsert.append(_book_row(live))
    return rs
