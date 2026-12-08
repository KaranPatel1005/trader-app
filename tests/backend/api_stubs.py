"""Stubs for the API tests that run without a database: a scripted service, dict profiles and a
database whose only use is the /health probe."""
import datetime as dt
import uuid
from contextlib import asynccontextmanager

from backend.api.app import AppDeps, create_app
from backend.auth.deps import User
from backend.clock import ManualClock
from backend.events import Hub
from backend.service import Refused
from backend.settings import Settings
from engine.calendar import SessionClock
from tests.helpers import ist

WEB_ORIGIN = "https://learn.example.test"
T0 = ist("2026-12-08 10:00")
# A fixed 2026-only calendar: the tests must not depend on the shipped holidays file, which
# gains 2027 when NSE publishes it.
HOLIDAYS_2026 = {"2026-01-26": "Republic Day", "2026-12-25": "Christmas"}


def user(uid: str, disabled: bool = False) -> User:
    return User(id=uid, email=f"{uid}@example.test", name=uid.title(), role="learner",
                disabled=disabled, disclaimer_accepted_at=T0)


class DictProfiles:
    def __init__(self, users: dict[str, User]):
        self.users = users

    async def get(self, user_id: str) -> User | None:
        return self.users.get(user_id)


class StubConn:
    def __init__(self, db: "StubDb"):
        self._db = db

    async def execute(self, *args):
        if self._db.down:
            raise OSError("database down")


class StubDb:
    def __init__(self):
        self.down = False

    @asynccontextmanager
    async def connection(self):
        yield StubConn(self)

    @asynccontextmanager
    async def transaction(self):
        yield StubConn(self)


class StubService:
    """Answers like ExchangeService. Set `fail` to an exception to raise it from every call,
    or `reject` to a reason to place REJECTED orders."""

    def __init__(self, universe=("TCS", "INFY", "HAL")):
        self.clock = ManualClock(T0)
        self.session = SessionClock(dict(HOLIDAYS_2026))
        self.catching_up = False
        self.universe = list(universe)
        self.prices: dict[str, tuple[float, dt.datetime]] = {"TCS": (3900.0, T0),
                                                            "HAL": (4000.0, T0)}
        self.orders: dict[str, dict] = {}
        self.fail: Exception | None = None
        self.reject: str | None = None
        self.calls: list[tuple] = []
        self.provider_name = "fake"
        self.delayed_flag = False

    def _check(self) -> None:
        if self.fail is not None:
            raise self.fail

    async def place(self, user_id: str, req: dict) -> tuple[dict, bool]:
        self._check()
        self.calls.append(("place", user_id, req))
        for row in self.orders.values():
            if row["user_id"] == user_id and row["client_order_id"] == req["client_order_id"]:
                return row, False
        row = {**req, "id": str(uuid.uuid4()), "user_id": user_id,
               "status": "REJECTED" if self.reject else "OPEN", "reject_reason": self.reject}
        self.orders[row["id"]] = row
        return row, True

    def _own(self, user_id: str, order_id: str) -> dict:
        row = self.orders.get(order_id)
        if row is None or row["user_id"] != user_id:
            raise Refused(404, "Order not found")
        return row

    async def modify(self, user_id, order_id, qty=None, limit_price=None, trigger_price=None):
        self._check()
        self.calls.append(("modify", user_id, order_id, qty, limit_price, trigger_price))
        row = self._own(user_id, order_id)
        row.update({k: v for k, v in (("qty", qty), ("limit_price", limit_price),
                                      ("trigger_price", trigger_price)) if v is not None})
        return row

    async def cancel(self, user_id, order_id):
        self._check()
        self.calls.append(("cancel", user_id, order_id))
        row = self._own(user_id, order_id)
        row["status"] = "CANCELLED"
        return row

    async def open_wallet(self, user_id, amount):
        self._check()
        self.calls.append(("open_wallet", user_id, amount))
        return {"id": "w1", "user_id": user_id, "start_amount": amount, "cash": amount,
                "blocked_cash": 0.0}

    async def reset_wallet(self, user_id, amount, actor=None):
        self._check()
        self.calls.append(("reset_wallet", user_id, amount, actor))
        return {"id": "w2", "user_id": user_id, "start_amount": amount, "cash": amount,
                "blocked_cash": 0.0}

    async def candles(self, symbol: str, day: dt.date) -> list[dict]:
        self._check()
        self.calls.append(("candles", symbol, day))
        if symbol not in self.universe:
            raise Refused(404, "Unknown symbol")
        return [{"t": T0.isoformat(), "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5}]

    def market(self) -> dict:
        self._check()
        universe = []
        for symbol in self.universe:
            price = self.prices.get(symbol)
            universe.append({"symbol": symbol, "ltp": None if price is None else price[0],
                             "at": None if price is None else price[1].isoformat(),
                             "stale": False})
        return {"open": True, "next_open": None, "universe": universe,
                "delayed": self.delayed_flag}

    def delayed(self, now: dt.datetime) -> bool:
        return self.delayed_flag

    def feed_status(self) -> dict:
        return {"enabled": True, "provider": self.provider_name, "last_tick_at": None,
                "ticks_last_minute": 0, "requests_last_minute": 0,
                "request_limit_per_minute": None, "stale_symbols": [],
                "delayed": self.delayed_flag, "login": None, "live": None}


def make_app(verifier, service=None, users=None, hub=None, db=None, **settings):
    deps = AppDeps(
        settings=Settings(_env_file=None, web_origin=WEB_ORIGIN, **settings),
        service=service or StubService(), verifier=verifier,
        profiles=DictProfiles(users if users is not None else {"u1": user("u1")}),
        db=db or StubDb(), hub=hub or Hub())
    return create_app(deps)
