"""Learner routes on the real ExchangeService and the test database (httpx2 in this loop)."""
import datetime as dt

import httpx2
import pytest
import pytest_asyncio

from backend.api.app import AppDeps, create_app
from backend.auth.tokens import Claims, InvalidToken
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.db.store import PgProfiles
from backend.settings import Settings
from tests.backend.api_stubs import user
from tests.db.helpers import make_user, one


@pytest.fixture
def holidays() -> dict[str, str]:
    """A fixed 2026-only calendar for svc, so /health's calendar_warning does not depend on the
    shipped holidays file (which gains 2027 when NSE publishes it)."""
    return {"2026-01-26": "Republic Day", "2026-12-25": "Christmas"}


class TokenIsUserId:
    """A verifier whose valid tokens are the user ids it was given."""

    def __init__(self):
        self.users: set[str] = set()

    def verify(self, token: str) -> Claims:
        if token not in self.users:
            raise InvalidToken("Invalid token")
        return Claims(sub=token, exp=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
                      email=None)


@pytest_asyncio.fixture
async def api(conn, svc, hub):
    verifier = TokenIsUserId()
    db = ConnectionDatabase(conn)
    app = create_app(AppDeps(settings=Settings(_env_file=None), service=svc, verifier=verifier,
                             profiles=PgProfiles(db), db=db, hub=hub))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                  base_url="http://t") as client:
        client.verifier = verifier
        yield client


async def signed_in(api, conn, email: str) -> tuple[str, dict]:
    uid = await make_user(conn, email)
    api.verifier.users.add(uid)
    return uid, {"Authorization": f"Bearer {uid}"}


async def test_disclaimer_wallet_order_cancel_flow(api, conn, clock, hub):
    uid, auth = await signed_in(api, conn, "fresh@x.test")
    inbox = hub.inbox(uid)
    r = await api.get("/me", headers=auth)
    assert r.status_code == 200 and r.json()["wallet"] is None
    assert r.json()["profile"]["disclaimer_accepted_at"] is None
    assert r.json()["wallet_limits"]["min"] == 10000 and r.json()["reset_count"] == 0

    r = await api.post("/wallet", json={"amount": 100000}, headers=auth)
    assert (r.status_code, r.json()) == (409, {"detail": "Accept the disclaimer first"})

    r = await api.post("/me/disclaimer", headers=auth)
    first = r.json()["disclaimer_accepted_at"]
    assert r.status_code == 200 and dt.datetime.fromisoformat(first) == clock.now()
    clock.advance(60)
    r = await api.post("/me/disclaimer", headers=auth)  # a repeat keeps the first time
    assert r.status_code == 200 and r.json()["disclaimer_accepted_at"] == first

    r = await api.post("/wallet", json={"amount": 100000}, headers=auth)
    assert r.status_code == 201 and r.json()["start_amount"] == 100000

    order = {"client_order_id": "c-1", "symbol": "TCS", "side": "BUY", "product": "MIS",
             "type": "LIMIT", "qty": 2, "limit_price": 3800.0}
    r = await api.post("/orders", json=order, headers=auth)
    assert r.status_code == 201 and r.json()["status"] == "OPEN"
    oid = r.json()["id"]
    dup = await api.post("/orders", json=order, headers=auth)
    assert dup.status_code == 200 and dup.json()["id"] == oid
    wallet = (await api.get("/me", headers=auth)).json()["wallet"]
    assert wallet["blocked_cash"] > 0 and wallet["free_cash"] < 100000

    r = await api.delete(f"/orders/{oid}", headers=auth)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    wallet = (await api.get("/me", headers=auth)).json()["wallet"]
    assert (wallet["cash"], wallet["blocked_cash"], wallet["free_cash"]) == (100000, 0, 100000)
    assert await one(conn, "select status from orders where id = %s", oid) == "CANCELLED"

    kinds = [m["type"] for m in inbox]
    assert kinds.count("order") == 2 and "wallet" in kinds
    assert inbox[-1]["type"] == "wallet" and inbox[-1]["wallet"]["free_cash"] == 100000


async def test_open_wallet_amount_out_of_range_422(api, conn, clock):
    uid, auth = await signed_in(api, conn, "range@x.test")
    await store.set_disclaimer(conn, uid, clock.now())
    r = await api.post("/wallet", json={"amount": 5}, headers=auth)
    assert r.status_code == 422 and r.json()["detail"].startswith("Amount must be between")
    assert await store.active_wallet(conn, uid) is None


async def test_reset_and_reset_count(api, conn, learner):
    api.verifier.users.add(learner)
    auth = {"Authorization": f"Bearer {learner}"}
    r = await api.post("/wallet/reset", json={"amount": 50000}, headers=auth)
    assert r.status_code == 200 and r.json()["start_amount"] == 50000
    me = (await api.get("/me", headers=auth)).json()
    assert me["reset_count"] == 1 and me["wallet"]["start_amount"] == 50000


async def test_other_users_order_404(api, conn, learner):
    api.verifier.users.add(learner)
    auth = {"Authorization": f"Bearer {learner}"}
    order = {"client_order_id": "c-9", "symbol": "TCS", "side": "BUY", "product": "MIS",
             "type": "LIMIT", "qty": 1, "limit_price": 3800.0}
    oid = (await api.post("/orders", json=order, headers=auth)).json()["id"]
    _, other = await signed_in(api, conn, "other@x.test")
    r = await api.delete(f"/orders/{oid}", headers=other)
    assert (r.status_code, r.json()) == (404, {"detail": "Order not found"})
    r = await api.patch(f"/orders/{oid}", json={"qty": 2}, headers=other)
    assert (r.status_code, r.json()) == (404, {"detail": "Order not found"})
    assert await one(conn, "select qty from orders where id = %s", oid) == 1


async def test_health_and_market(api, conn, learner):
    body = (await api.get("/health")).json()
    assert (body["status"], body["db"], body["catching_up"]) == ("ok", True, False)
    assert body["calendar_warning"] == "Trading calendar for 2027 is not loaded"
    api.verifier.users.add(learner)
    market = (await api.get("/market", headers={"Authorization": f"Bearer {learner}"})).json()
    tcs = next(u for u in market["universe"] if u["symbol"] == "TCS")
    assert market["open"] is True and tcs["ltp"] == 3900.0


class GhostProfiles:
    """Answers a signed-in, enabled user that has no profiles row (removed mid-request)."""

    async def get(self, user_id: str):
        return user(user_id)


async def test_disclaimer_for_a_vanished_profile_is_403(conn, svc, hub):
    verifier = TokenIsUserId()
    verifier.users.add("00000000-0000-0000-0000-00000000dead")
    db = ConnectionDatabase(conn)
    app = create_app(AppDeps(settings=Settings(_env_file=None), service=svc, verifier=verifier,
                             profiles=GhostProfiles(), db=db, hub=hub))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                  base_url="http://t") as client:
        r = await client.post("/me/disclaimer", headers={
            "Authorization": "Bearer 00000000-0000-0000-0000-00000000dead"})
    assert (r.status_code, r.json()) == (403, {"detail": "Account not set up"})
