import datetime as dt
import pytest

from engine.calendar import SessionClock, load_holidays
from engine.nsecore import IST
from backend.exchange.models import ExchangeConfig, OrderRequest, OrderType, Product, Side


def ist(s: str) -> dt.datetime:
    """'2026-12-08 10:00' -> IST-aware datetime."""
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)


@pytest.fixture
def clock():
    return SessionClock(load_holidays())


@pytest.fixture
def config():
    return ExchangeConfig(frozenset({"TCS", "INFY", "HAL"}))


@pytest.fixture
def ids():
    counters: dict[str, int] = {}

    def new_id(prefix: str) -> str:
        counters[prefix] = counters.get(prefix, 0) + 1
        return f"{prefix}{counters[prefix]}"
    return new_id


@pytest.fixture
def req():
    def make(client_id, symbol, side, product, type, qty, limit=None, trigger=None,
             user="u1", wallet="w1"):
        return OrderRequest(user, wallet, client_id, symbol, Side(side), Product(product),
                            OrderType(type), qty, limit, trigger)
    return make
