"""End to end on the test database: the API, the real ExchangeService and the FeedLoop. A learner
accepts the disclaimer, opens a wallet and places a limit buy; the next feed step fills it."""
import datetime as dt

import httpx2
import pytest_asyncio

from backend.api.app import AppDeps, create_app
from backend.auth.tokens import Claims, InvalidToken
from backend.clock import ManualClock
from backend.db.database import ConnectionDatabase
from backend.db.store import PgProfiles
from backend.feed import FeedLoop
from backend.service import ExchangeService
from backend.settings import Settings
from tests.db.helpers import RecordingHub, ScriptedProvider, make_user, one, set_ltp
from tests.helpers import ist


class StubVerifier:
    """Valid tokens are the user ids it was given."""

    def __init__(self):
        self.users: set[str] = set()

    def verify(self, token: str) -> Claims:
        if token not in self.users:
            raise InvalidToken("Invalid token")
        return Claims(sub=token, exp=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
                      email=None)


@pytest_asyncio.fixture
async def world(conn):
    clock = ManualClock(ist("2026-12-08 10:00"))
    provider = ScriptedProvider(ltp={"TCS": 3900.0, "INFY": 1500.0, "HAL": 4000.0})
    hub = RecordingHub()
    db = ConnectionDatabase(conn)
    service = ExchangeService(db, clock, provider, hub)
    await service.start()
    verifier = StubVerifier()
    app = create_app(AppDeps(settings=Settings(_env_file=None), service=service,
                             verifier=verifier, profiles=PgProfiles(db), db=db, hub=hub))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                  base_url="http://t") as client:
        yield {"api": client, "clock": clock, "provider": provider, "hub": hub,
               "verifier": verifier, "feed": FeedLoop(service, provider, clock, 1.0)}


async def test_end_to_end_limit_order_fills(world, conn):
    api, clock, provider, hub, feed = (world[k] for k in ("api", "clock", "provider", "hub",
                                                          "feed"))
    uid = await make_user(conn, "learner@x.test")
    world["verifier"].users.add(uid)
    auth = {"Authorization": f"Bearer {uid}"}

    await feed.run_once()  # 10:00: live prices
    market = (await api.get("/market", headers=auth)).json()
    [tcs] = [s for s in market["universe"] if s["symbol"] == "TCS"]
    assert market["open"] and tcs["ltp"] == 3900.0 and not tcs["stale"]

    assert (await api.post("/me/disclaimer", headers=auth)).status_code == 200
    r = await api.post("/wallet", json={"amount": 100000}, headers=auth)
    assert r.status_code == 201
    order = {"client_order_id": "e2e-1", "symbol": "TCS", "side": "BUY", "product": "MIS",
             "type": "LIMIT", "qty": 10, "limit_price": 3900.0}
    r = await api.post("/orders", json=order, headers=auth)
    assert r.status_code == 201 and r.json()["status"] == "OPEN"
    oid = r.json()["id"]

    inbox = hub.inbox(uid, ["TCS"])
    clock.advance(1)
    set_ltp(provider, TCS=3899.0)
    await feed.run_once()

    assert inbox[0] == {"type": "price", "symbol": "TCS", "ltp": 3899.0,
                        "at": clock.now().isoformat()}
    kinds = [m["type"] for m in inbox[1:]]
    assert kinds[:2] == ["order", "fill"]
    assert inbox[1]["order"]["id"] == oid and inbox[1]["order"]["status"] == "FILLED"
    fill = inbox[2]["fill"]
    assert fill["order_id"] == oid and fill["price"] == 3899.0 and fill["qty"] == 10

    charges = fill["charges"]["total"]
    assert charges > 0
    wallet = (await api.get("/me", headers=auth)).json()["wallet"]
    assert wallet["cash"] == round(100000 - 38990 - charges, 2)
    assert await one(conn, "select count(*) from fills where order_id=%s and source='live'",
                     oid) == 1
    assert await one(conn, "select status from orders where id=%s", oid) == "FILLED"
