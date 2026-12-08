"""Data model for the practice exchange. Pure dataclasses, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from backend.exchange.charges import DELIVERY, INTRADAY, Rates


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Product(str, Enum):
    MIS = "MIS"
    CNC = "CNC"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"
    SLM = "SL-M"


class Status(str, Enum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class PriceTick:
    symbol: str
    ltp: float
    at: datetime


@dataclass(frozen=True)
class OrderRequest:
    user_id: str
    wallet_id: str
    client_order_id: str
    symbol: str
    side: Side
    product: Product
    type: OrderType
    qty: int
    limit_price: float | None = None
    trigger_price: float | None = None


@dataclass
class Order:
    id: str
    user_id: str
    wallet_id: str
    client_order_id: str
    symbol: str
    side: Side
    product: Product
    type: OrderType
    qty: int
    limit_price: float | None
    trigger_price: float | None
    status: Status
    placed_at: datetime
    updated_at: datetime
    triggered: bool = False
    blocked_cash: float = 0.0
    reject_reason: str | None = None
    square_off: bool = False
    # Placement sequence number from ExchangeState.order_seq: breaks placed_at ties, so no
    # walk over orders depends on dict order.
    seq: int = 0


@dataclass
class Fill:
    id: str
    order_id: str
    user_id: str
    wallet_id: str
    symbol: str
    side: Side
    product: Product
    qty: int
    price: float
    ltp: float
    at: datetime
    source: str  # "live" or "catch_up"
    charges: dict


@dataclass
class Lot:
    qty: int
    price: float
    charges: float  # remaining buy-leg charges for this lot
    at: datetime  # when the buy filled (required: dates the lot for the square-off)
    buy_fill_id: str = ""  # id of the buy fill that opened the lot ("" in an older save)


@dataclass
class Wallet:
    id: str
    user_id: str
    start_amount: float
    cash: float
    blocked_cash: float = 0.0

    @property
    def free_cash(self) -> float:
        return round(self.cash - self.blocked_cash, 2)


@dataclass
class Position:
    """An open MIS position, held as FIFO buy lots."""
    wallet_id: str
    user_id: str
    symbol: str
    lots: list[Lot] = field(default_factory=list)

    @property
    def qty(self) -> int:
        return sum(lot.qty for lot in self.lots)

    @property
    def avg_price(self) -> float:
        q = self.qty
        return sum(lot.qty * lot.price for lot in self.lots) / q if q else 0.0


@dataclass
class Holding(Position):
    """A CNC (delivery) holding; same shape as Position."""


@dataclass
class Trade:
    id: str
    user_id: str
    wallet_id: str
    symbol: str
    product: Product
    qty: int
    buy_price: float
    sell_price: float
    buy_charges: float
    sell_charges: float
    gross: float
    net: float
    sell_fill_id: str
    closed_at: datetime
    opened_at: datetime  # `at` of the FIFO lot this trade closes (the buy fill's time)
    buy_fill_id: str  # buy_fill_id of that lot


@dataclass
class ExchangeState:
    wallets: dict[str, Wallet]
    orders: dict[str, Order]
    positions: dict[tuple[str, str], Position]
    holdings: dict[tuple[str, str], Holding]
    last_ticks: dict[str, PriceTick]
    squared_off_days: set[str]
    closed_days: set[str]
    # The latest call date seen (ISO date). Public calls stamped before it are refused.
    latest_day: str | None = None
    # The seq the next order gets (greater than every order's seq).
    order_seq: int = 0

    @classmethod
    def empty(cls) -> ExchangeState:
        return cls({}, {}, {}, {}, {}, set(), set())


def _key_id(x):
    return x.id


def _key_pos(x):
    return (x.wallet_id, x.symbol)


_CHANGE_KEYS = {"orders": _key_id, "fills": _key_id, "wallets": _key_id, "trades": _key_id,
                "positions": _key_pos, "holdings": _key_pos, "notes": lambda n: n}


@dataclass
class Changes:
    """Everything one call changed. The lists may hold other users' entities (an action first
    closes earlier days for everyone), and their objects are the engine's live ones: serialise
    them before the next call (see README.md).

    `result` is the order the caller acted on: set by place (the new order, accepted or
    rejected, or the existing order on a duplicate client_order_id), and by modify and cancel
    when they applied. It is None for a refused modify or cancel (the reason is in notes) and
    for every other call. Answer the caller from `result`, never from orders[0].
    """
    orders: list = field(default_factory=list)
    fills: list = field(default_factory=list)
    wallets: list = field(default_factory=list)
    positions: list = field(default_factory=list)
    holdings: list = field(default_factory=list)
    trades: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    result: Order | None = None

    def merge(self, other: Changes) -> Changes:
        """Combine two change sets; items with the same identity collapse to the latest, which
        moves to the end. `result` is kept from whichever side has one (other's if both)."""
        out = {}
        for name, key in _CHANGE_KEYS.items():
            merged: dict = {}
            for item in getattr(self, name) + getattr(other, name):
                k = key(item)
                merged.pop(k, None)  # latest wins, and moves to the end
                merged[k] = item
            out[name] = list(merged.values())
        result = other.result if other.result is not None else self.result
        return Changes(**out, result=result)


@dataclass(frozen=True)
class ExchangeConfig:
    universe: frozenset[str]
    tick: float = 0.05
    slippage_pct: float = 0.05
    market_buffer_pct: float = 1.0
    stale_seconds: int = 60
    intraday: Rates = INTRADAY
    delivery: Rates = DELIVERY

    def __post_init__(self):
        for symbol in self.universe:
            if not isinstance(symbol, str) or not symbol or "|" in symbol:
                raise ValueError(f"universe symbols must be non-empty strings without '|': "
                                 f"{symbol!r}")
