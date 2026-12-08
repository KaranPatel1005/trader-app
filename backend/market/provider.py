"""Price-only market data interface. It has no order, portfolio or funds method."""
import datetime as dt
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from engine.core import Bar


@dataclass(frozen=True)
class Quote:
    symbol: str
    ltp: float
    open: float
    high: float
    low: float
    prev_close: float
    at: dt.datetime


class MarketDataProvider(Protocol):
    async def get_ltp(self, symbols: list[str]) -> dict[str, float]: ...

    async def get_quote(self, symbol: str) -> Quote: ...

    async def get_intraday_candles(self, symbol: str, day: date, interval_minutes: int = 1) -> list[Bar]: ...
