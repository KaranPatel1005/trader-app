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


class ProviderUnavailable(Exception):
    """The price provider cannot answer now. The message is a type name or a fixed text, never a secret."""


class NotLoggedIn(ProviderUnavailable):
    """No valid Groww access token (not logged in yet, expired at 06:00, or the feed is switched off)."""


class TokenRejected(ProviderUnavailable):
    """Groww refused the access token (authentication or authorisation). The session drops its client."""
