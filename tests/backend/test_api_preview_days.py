"""POST /orders/preview and GET /days/{symbol}/{day}: a real ExchangeService engine (no database,
no network) behind the real routes. Its `place` runs the engine only, so a preview can be
compared with the cash a real place blocks."""
import datetime as dt
import gzip
import json

import pytest
from fastapi.testclient import TestClient

from backend.clock import ManualClock
from backend.db import store
from backend.events import Hub
from backend.exchange import Exchange, OrderRequest, PriceTick, state_to_dict
from backend.exchange.charges import INTRADAY, leg_charges
from backend.exchange.models import Holding, Lot
from backend.service import ExchangeService, _new_id
from backend.settings_store import DEFAULTS, AppSettings
from backend.storage import StorageError
from tests.backend.api_stubs import HOLIDAYS_2026, StubDb, make_app, user
from tests.helpers import ist

T_OPEN = ist("2026-12-08 10:00")
BODY = {"symbol": "TCS", "side": "BUY", "product": "MIS", "type": "LIMIT", "qty": 10,
        "limit_price": 100.0}


class Events(Hub):
    def __init__(self):
        super().__init__()
        self.published = []

    async def publish_user_events(self, events):
        self.published.append(events)


class FakeStorage:
    def __init__(self, data=None, fail=False):
        self.data, self.fail, self.paths = data, fail, []

    async def download(self, path):
        self.paths.append(path)
        if self.fail:
            raise StorageError(502, "x")
        return self.data


class EngineService(ExchangeService):
    """The real service with a real engine; `place` skips the database."""

    async def place(self, user_id, req):
        wallet = self._wallet_of(user_id)
        order = self._ex.place(OrderRequest(
            user_id, wallet.id, req["client_order_id"], req["symbol"], req["side"],
            req["product"], req["type"], req["qty"], req.get("limit_price"),
            req.get("trigger_price")), self._clock.now()).result
        return self._order_row(order), True


def make_service(now=T_OPEN, ltp=200.0, wallet=True, storage=None):
    service = EngineService(StubDb(), ManualClock(now), provider=None, hub=Events(),
                            storage=storage)
    service._settings = AppSettings.from_rows(DEFAULTS.items())
    service._session = service._settings.session_clock(dict(HOLIDAYS_2026))
    service._ex = Exchange(service._settings.exchange_config(), service._session, _new_id, None)
    service._live_from = now
    for symbol in ("TCS", "INFY"):
        service._ex.on_tick(PriceTick(symbol, ltp, now))
    if wallet:
        service._ex.open_wallet("u1", 100_000.0, now)
    return service


@pytest.fixture
def service():
    return make_service()


def client_for(verifier, service):
    app = make_app(verifier, service=service, users={"u1": user("u1")})
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(verifier, service):
    with client_for(verifier, service) as c:
        yield c


@pytest.fixture
def auth(make_token):
    return {"Authorization": f"Bearer {make_token('u1')}"}


def test_preview_limit_buy_matches_place_block(client, auth):
    r = client.post("/orders/preview", json=BODY, headers=auth)
    assert r.status_code == 200
    body = r.json()
    charges = leg_charges("BUY", 10, 100.0, INTRADAY)["total"]
    assert body["ok"] is True and body["reason"] is None
    assert body["charges"] == charges and body["needs"] == round(10 * 100 + charges, 2)
    placed = client.post("/orders", json={**BODY, "client_order_id": "c-1"}, headers=auth)
    assert placed.status_code == 201 and placed.json()["status"] == "OPEN"
    assert body["needs"] == placed.json()["blocked_cash"]


def test_preview_market_buy_uses_buffer(client, auth):
    body = client.post("/orders/preview", headers=auth,
                       json={**BODY, "type": "MARKET", "qty": 5, "limit_price": None}).json()
    charges = leg_charges("BUY", 5, 202.0, INTRADAY)["total"]
    assert body["ok"] is True and body["charges"] == charges
    assert body["needs"] == round(5 * 202.0 + charges, 2)


def test_preview_sell_needs_zero(verifier, auth):
    service = make_service()
    wallet = service._wallet_of("u1")
    service._ex.state.holdings[(wallet.id, "TCS")] = Holding(wallet.id, "u1", "TCS", [Lot(10, 150.0, 5.0, T_OPEN)])
    with client_for(verifier, service) as client:
        body = client.post("/orders/preview", headers=auth, json={
            **BODY, "side": "SELL", "product": "CNC", "qty": 5, "limit_price": 210.0}).json()
    assert body["ok"] is True and body["needs"] == 0
    delivery = service._ex._config.delivery
    assert body["charges"] == leg_charges("SELL", 5, 210.0, delivery)["total"] > 0


def test_preview_refusal_is_200(verifier, auth):
    with client_for(verifier, make_service(now=ist("2026-12-08 08:00"))) as client:
        r = client.post("/orders/preview", json=BODY, headers=auth)
    assert r.status_code == 200
    charges = leg_charges("BUY", 10, 100.0, INTRADAY)["total"]
    assert r.json() == {"ok": False, "reason": "Market closed", "charges": charges,
                        "needs": round(1000 + charges, 2)}
    with client_for(verifier, make_service()) as client:
        r = client.post("/orders/preview", headers=auth, json={**BODY, "limit_price": 50000.0})
    body = r.json()
    charges = leg_charges("BUY", 10, 50000.0, INTRADAY)["total"]
    assert (r.status_code, body["ok"], body["reason"]) == (200, False, "Not enough free cash")
    assert body["needs"] == round(10 * 50000.0 + charges, 2) and body["charges"] == charges


def test_preview_closed_market_still_reports_needs(verifier, auth):
    with client_for(verifier, make_service()) as client:
        open_body = client.post("/orders/preview", json=BODY, headers=auth).json()
    with client_for(verifier, make_service(now=ist("2026-12-08 08:00"))) as client:
        closed = client.post("/orders/preview", json=BODY, headers=auth).json()
    assert closed["reason"] == "Market closed" and open_body["reason"] is None
    assert closed["needs"] == open_body["needs"] > 0
    assert closed["charges"] == open_body["charges"] > 0


def test_preview_market_without_tick_is_zero_and_bad_fields_too(verifier, auth):
    service = make_service()
    service._ex.state.last_ticks.clear()
    with client_for(verifier, service) as client:
        r = client.post("/orders/preview", headers=auth,
                        json={**BODY, "type": "MARKET", "limit_price": None}).json()
        bad = client.post("/orders/preview", headers=auth,
                          json={**BODY, "limit_price": 100.03}).json()
        limit = client.post("/orders/preview", json=BODY, headers=auth).json()
    assert (r["needs"], r["charges"]) == (0.0, 0.0) and r["reason"] == "Price not live right now"
    assert (bad["needs"], bad["charges"]) == (0.0, 0.0)
    assert limit["needs"] > 0 and limit["reason"] == "Price not live right now"


def test_preview_changes_nothing(client, auth, service):
    wallet, before = service._wallet_of("u1"), state_to_dict(service._ex.state)
    for payload in (BODY, {**BODY, "limit_price": 50000.0}):
        assert client.post("/orders/preview", json=payload, headers=auth).status_code == 200
    assert wallet.blocked_cash == 0.0 and service._ex.state.orders == {}
    assert state_to_dict(service._ex.state) == before
    assert service._hub.published == []


def test_preview_catching_up_503(verifier, auth):
    service = make_service()
    service._catching_up = True
    with client_for(verifier, service) as client:
        r = client.post("/orders/preview", json=BODY, headers=auth)
    assert (r.status_code, r.json()) == (503, {"detail": "Practice exchange is catching up"})


def test_preview_unknown_symbol_404(client, auth):
    r = client.post("/orders/preview", json={**BODY, "symbol": "NOPE"}, headers=auth)
    assert (r.status_code, r.json()) == (404, {"detail": "Unknown symbol"})


def test_preview_no_wallet_409(verifier, auth):
    with client_for(verifier, make_service(wallet=False)) as client:
        r = client.post("/orders/preview", json=BODY, headers=auth)
    assert (r.status_code, r.json()) == (409, {"detail": "Choose a practice amount first"})


def test_preview_needs_login_and_strict_body(client, auth):
    assert client.post("/orders/preview", json=BODY).status_code == 401
    assert client.post("/orders/preview", headers=auth,
                       json={**BODY, "qty": "10"}).status_code == 422


# ---- GET /days/{symbol}/{day} ---------------------------------------------------------------

BAR = {"t": "2026-12-01T09:15:00+05:30", "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 99}


def gz(bars):
    return gzip.compress(json.dumps({"symbol": "TCS", "day": "2026-12-01", "interval": 1,
                                     "bars": bars}).encode())


def with_row(monkeypatch, path):
    async def fake(conn, symbol, day):
        return path

    monkeypatch.setattr(store, "get_stock_day_path", fake)


def test_day_from_storage(verifier, auth, monkeypatch):
    storage = FakeStorage(gz([BAR]))
    with_row(monkeypatch, "stock-days/2026/12/01/TCS.json.gz")
    with client_for(verifier, make_service(storage=storage)) as client:
        r = client.get("/days/TCS/2026-12-01", headers=auth)
    assert r.status_code == 200
    assert r.json() == [{"t": BAR["t"], "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5}]
    assert storage.paths == ["2026/12/01/TCS.json.gz"]


def test_day_today_falls_back_to_candles(verifier, auth, monkeypatch):
    with_row(monkeypatch, None)
    service = make_service()
    called = []

    async def candles(symbol, day):
        called.append((symbol, day))
        return [{"t": "x", "o": 1, "h": 1, "l": 1, "c": 1}]

    service.candles = candles
    with client_for(verifier, service) as client:
        r = client.get("/days/TCS/2026-12-08", headers=auth)
    assert r.status_code == 200 and r.json() == [{"t": "x", "o": 1, "h": 1, "l": 1, "c": 1}]
    assert called == [("TCS", dt.date(2026, 12, 8))]


def test_day_not_saved_404(verifier, auth, monkeypatch):
    with_row(monkeypatch, None)
    with client_for(verifier, make_service()) as client:
        r = client.get("/days/TCS/2026-12-01", headers=auth)
    assert (r.status_code, r.json()) == (404, {"detail": "Day not saved"})


def test_day_storage_failure_503(verifier, auth, monkeypatch):
    with_row(monkeypatch, "stock-days/2026/12/01/TCS.json.gz")
    with client_for(verifier, make_service(storage=FakeStorage(fail=True))) as client:
        assert client.get("/days/TCS/2026-12-01", headers=auth).status_code == 503


@pytest.mark.parametrize("path", ["/days/tcs/2026-12-01", "/days/TCS/2026-13-01",
                                  "/days/TCS/yesterday", "/days/TCS/1764547200",
                                  "/days/TCS/2026-12-01T00:00:00Z", "/days/TCS/2026-02-30", "/days/" + "A" * 33 + "/2026-12-01"])
def test_day_bad_symbol_or_day_422(client, auth, path):
    assert client.get(path, headers=auth).status_code == 422


def test_day_needs_login_401(client):
    assert client.get("/days/TCS/2026-12-01").status_code == 401
