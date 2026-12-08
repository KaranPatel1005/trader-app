"""Learner HTTP routes on a stub service (no database)."""
import logging
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.service import Refused, SaveFailed
from engine.calendar import SessionClock
from tests.backend.api_stubs import HOLIDAYS_2026, WEB_ORIGIN, StubDb, StubService, make_app, user

LIMIT = {"client_order_id": "c-1", "symbol": "TCS", "side": "BUY", "product": "MIS",
         "type": "LIMIT", "qty": 1, "limit_price": 3800.0}


@pytest.fixture
def service():
    return StubService()


@pytest.fixture
def db():
    return StubDb()


@pytest.fixture
def client(verifier, service, db):
    app = make_app(verifier, service=service, db=db,
                   users={"u1": user("u1"), "u2": user("u2"), "off": user("off", disabled=True)})
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def auth(make_token):
    return {"Authorization": f"Bearer {make_token('u1')}"}


def test_place_created_201_duplicate_200(client, auth, service):
    r1 = client.post("/orders", json=LIMIT, headers=auth)
    r2 = client.post("/orders", json=LIMIT, headers=auth)
    assert (r1.status_code, r2.status_code) == (201, 200) and r1.json()["id"] == r2.json()["id"]
    assert service.calls[0] == ("place", "u1", {**LIMIT, "trigger_price": None})


def test_rejected_order_is_201_with_reason(client, auth, service):
    service.reject = "Market closed"
    r = client.post("/orders", json=LIMIT, headers=auth)
    assert r.status_code == 201
    assert (r.json()["status"], r.json()["reject_reason"]) == ("REJECTED", "Market closed")


def test_refused_maps_status_and_detail(client, auth, service):
    service.fail = Refused(409, "Choose a practice amount first")
    r = client.post("/orders", json=LIMIT, headers=auth)
    assert (r.status_code, r.json()) == (409, {"detail": "Choose a practice amount first"})


def test_save_failed_is_503(client, auth, service):
    service.fail = SaveFailed()
    r = client.post("/wallet", json={"amount": 100000}, headers=auth)
    assert (r.status_code, r.json()) == (503, {"detail": "Could not save, try again"})


def test_unexpected_error_is_plain_500(client, auth, service):
    service.fail = RuntimeError("secret internal text")
    r = client.post("/orders", json=LIMIT, headers=auth)
    assert (r.status_code, r.json()) == (500, {"detail": "Internal error"})
    assert "secret" not in r.text


def test_order_not_found_404(client, auth):
    for call in (client.delete, lambda url, headers: client.patch(url, json={"qty": 2},
                                                                   headers=headers)):
        r = call(f"/orders/{uuid.uuid4()}", headers=auth)
        assert (r.status_code, r.json()) == (404, {"detail": "Order not found"})


def test_other_users_order_is_404(client, auth, make_token):
    oid = client.post("/orders", json=LIMIT, headers=auth).json()["id"]
    other = {"Authorization": f"Bearer {make_token('u2')}"}
    assert client.delete(f"/orders/{oid}", headers=other).status_code == 404
    r = client.patch(f"/orders/{oid}", json={"qty": 2}, headers=other)
    assert (r.status_code, r.json()) == (404, {"detail": "Order not found"})


def test_modify_and_cancel(client, auth, service):
    oid = client.post("/orders", json=LIMIT, headers=auth).json()["id"]
    r = client.patch(f"/orders/{oid}", json={"limit_price": 3790.5}, headers=auth)
    assert r.status_code == 200 and r.json()["limit_price"] == 3790.5
    assert service.calls[-1] == ("modify", "u1", oid, None, 3790.5, None)
    r = client.delete(f"/orders/{oid}", headers=auth)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"


def test_order_id_must_be_uuid(client, auth):
    assert client.delete("/orders/not-a-uuid", headers=auth).status_code == 422
    assert client.patch("/orders/123", json={"qty": 1}, headers=auth).status_code == 422


@pytest.mark.parametrize("cid", ["a|b", "squareoff-x", "", "x" * 65, "a b"])
def test_bad_client_order_id_422(client, auth, service, cid):
    r = client.post("/orders", json={**LIMIT, "client_order_id": cid}, headers=auth)
    assert r.status_code == 422 and service.calls == []


def test_longest_client_order_id_ok(client, auth):
    r = client.post("/orders", json={**LIMIT, "client_order_id": "x" * 64}, headers=auth)
    assert r.status_code == 201


@pytest.mark.parametrize("symbol", ["", "A|B", "tcs", "X" * 33])
def test_bad_symbol_422(client, auth, service, symbol):
    r = client.post("/orders", json={**LIMIT, "symbol": symbol}, headers=auth)
    assert r.status_code == 422 and service.calls == []


def test_symbol_with_ampersand_ok(client, auth):
    r = client.post("/orders", json={**LIMIT, "symbol": "M&M"}, headers=auth)
    assert r.status_code == 201


def test_orders_need_sign_in(client):
    assert client.post("/orders", json=LIMIT).status_code == 401
    assert client.get("/market").status_code == 401


def test_disabled_user_403(client, make_token):
    r = client.get("/market", headers={"Authorization": f"Bearer {make_token('off')}"})
    assert r.status_code == 403


def test_wallet_routes(client, auth, service):
    r = client.post("/wallet", json={"amount": 100000}, headers=auth)
    assert r.status_code == 201 and r.json()["start_amount"] == 100000
    r = client.post("/wallet/reset", json={"amount": 50000}, headers=auth)
    assert r.status_code == 200 and r.json()["start_amount"] == 50000
    assert service.calls == [("open_wallet", "u1", 100000), ("reset_wallet", "u1", 50000, None)]


@pytest.mark.parametrize("body", [{}, {"amount": "100000"}, {"amount": None}, {"amount": True}])
def test_wallet_amount_must_be_a_number(client, auth, service, body):
    assert client.post("/wallet", json=body, headers=auth).status_code == 422
    assert service.calls == []


def test_market_route(client, auth):
    r = client.get("/market", headers=auth)
    assert r.status_code == 200 and [u["symbol"] for u in r.json()["universe"]] == [
        "TCS", "INFY", "HAL"]
    assert r.json()["delayed"] is False


def test_candles_route(client, auth, service):
    r = client.get("/market/TCS/candles", headers=auth)
    assert r.status_code == 200 and r.json()[0]["c"] == 1.5
    assert service.calls[-1] == ("candles", "TCS", service.clock.now().date())
    r = client.get("/market/NOPE/candles", headers=auth)
    assert (r.status_code, r.json()) == (404, {"detail": "Unknown symbol"})


def test_cors_only_web_origin(client):
    pre = {"Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "Authorization"}
    bad = client.options("/orders", headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" not in bad.headers
    good = client.options("/orders", headers={"Origin": WEB_ORIGIN, **pre})
    assert good.headers["access-control-allow-origin"] == WEB_ORIGIN
    assert "access-control-allow-credentials" not in good.headers


def test_health_no_auth(client):
    body = client.get("/health").json()
    assert body["status"] in ("ok", "degraded")
    assert body == {"status": "ok", "db": True, "catching_up": False, "delayed": False,
                    "provider": "fake",
                    "calendar_warning": "Trading calendar for 2027 is not loaded"}


def test_health_degraded_when_db_down_or_catching_up(client, db, service):
    db.down = True
    assert client.get("/health").json()["status"] == "degraded"
    assert client.get("/health").json()["db"] is False
    db.down, service.catching_up = False, True
    body = client.get("/health").json()
    assert (body["status"], body["db"], body["catching_up"]) == ("degraded", True, True)


def test_calendar_warning_only_from_december(client, service):
    service.clock.set(service.clock.now().replace(month=11, day=30, hour=23, minute=59))
    assert client.get("/health").json()["calendar_warning"] is None
    service.clock.set(service.clock.now().replace(month=12, day=1, hour=0, minute=0))
    assert client.get("/health").json()["calendar_warning"] == (
        "Trading calendar for 2027 is not loaded")
    service.session = SessionClock({**HOLIDAYS_2026, "2027-01-26": "Republic Day"})
    assert client.get("/health").json()["calendar_warning"] is None


def test_unhandled_error_500_with_cors_and_nothing_logged(verifier, make_token, caplog):
    service = StubService()
    service.fail = RuntimeError("SENTINEL-internal-detail")
    app = make_app(verifier, service=service)
    auth = {"Authorization": f"Bearer {make_token('u1')}", "Origin": WEB_ORIGIN}
    # raise_server_exceptions=True: the error must not escape the app (uvicorn would log the
    # traceback, message included).
    with caplog.at_level(logging.DEBUG), TestClient(app) as c:
        r = c.post("/orders", json=LIMIT, headers=auth)
        evil = c.post("/orders", json=LIMIT, headers={**auth, "Origin": "https://evil.example"})
    assert (r.status_code, r.json()) == (500, {"detail": "Internal error"})
    assert r.headers["access-control-allow-origin"] == WEB_ORIGIN
    assert evil.status_code == 500 and "access-control-allow-origin" not in evil.headers
    assert "SENTINEL" not in r.text and "SENTINEL" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_validation_error_is_plain_and_never_echoes_input(client, auth, service):
    r = client.post("/orders", json={**LIMIT, "qty": "SENTINEL-5"}, headers=auth)
    assert (r.status_code, r.json()) == (422, {"detail": "Invalid request: qty"})
    assert "SENTINEL" not in r.text
    r = client.post("/orders", content=b"{not json SENTINEL", headers={
        **auth, "Content-Type": "application/json"})
    assert r.status_code == 422 and "SENTINEL" not in r.text
    assert r.json()["detail"].startswith("Invalid request")
    r = client.delete("/orders/SENTINEL", headers=auth)
    assert (r.status_code, r.json()) == (422, {"detail": "Invalid request: order_id"})
    assert service.calls == []


@pytest.mark.parametrize("field,value", [
    ("qty", True), ("qty", "5"), ("qty", 5.0), ("limit_price", True), ("limit_price", "3800"),
    ("trigger_price", False)])
def test_order_numbers_are_strict(client, auth, service, field, value):
    r = client.post("/orders", json={**LIMIT, field: value}, headers=auth)
    assert r.status_code == 422
    oid = client.post("/orders", json=LIMIT, headers=auth).json()["id"]
    r = client.patch(f"/orders/{oid}", json={field: value}, headers=auth)
    assert r.status_code == 422
    assert [c[0] for c in service.calls] == ["place"]


def test_integer_price_still_accepted(client, auth):
    r = client.post("/orders", json={**LIMIT, "limit_price": 3800}, headers=auth)
    assert r.status_code == 201 and r.json()["limit_price"] == 3800


def test_api_docs_only_in_dev(verifier):
    with TestClient(make_app(verifier)) as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == 404, path
    dev = make_app(verifier, dev_clock_start="2026-12-08T10:00:00+05:30")
    with TestClient(dev) as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == 200, path
