"""The WebSocket on a stub service and a real Hub (no database)."""
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.events import Hub
from tests.backend.api_stubs import T0, WEB_ORIGIN, StubService, make_app, user

ORIGIN = {"origin": WEB_ORIGIN}


@pytest.fixture
def hub():
    return Hub()


@pytest.fixture
def service():
    return StubService()


def _client(verifier, service, hub, **settings):
    app = make_app(verifier, service=service, hub=hub,
                   users={"u1": user("u1"), "u2": user("u2"), "off": user("off", disabled=True)},
                   **settings)
    return TestClient(app)


@pytest.fixture
def client(verifier, service, hub):
    with _client(verifier, service, hub) as c:
        yield c


def closed_with(ws) -> tuple[int, str]:
    with pytest.raises(WebSocketDisconnect) as e:
        ws.receive_json()
    return e.value.code, e.value.reason


@contextmanager
def signed_in(client, token):
    """Open a socket, sign in and read the ready message; the socket closes when the block
    ends (even if an assertion in it fails)."""
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        ws.send_json({"type": "auth", "token": token})
        assert ws.receive_json() == {"type": "ready"}
        yield ws


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {}])
def test_ws_rejects_bad_origin(client, headers):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers=headers):
            pass


def test_ws_needs_auth_first(verifier, service, hub):
    with _client(verifier, service, hub, ws_auth_timeout=0.2) as c:
        with c.websocket_connect("/ws", headers=ORIGIN) as ws:
            assert closed_with(ws) == (4401, "Not signed in")


@pytest.mark.parametrize("first", [{"type": "watch", "symbols": ["TCS"]}, {"type": "auth"},
                                   {"type": "auth", "token": 5}, ["auth"]])
def test_ws_first_message_must_be_auth(client, first):
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        ws.send_json(first)
        assert closed_with(ws) == (4401, "Not signed in")


def test_ws_non_json_first_message_4401(client):
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        ws.send_text("not json")
        assert closed_with(ws) == (4401, "Not signed in")


def test_ws_bad_token_4401(client, make_token):
    for token in ("a.b.c", make_token("u1", exp=-60)):
        with client.websocket_connect("/ws", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth", "token": token})
            assert closed_with(ws) == (4401, "Not signed in")


def test_ws_disabled_4403(client, make_token, hub):
    for sub in ("off", "nobody"):
        with client.websocket_connect("/ws", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth", "token": make_token(sub)})
            assert closed_with(ws)[0] == 4403
    assert hub._subs == set()


def test_ws_watch_gets_prices_for_watched_only(client, hub, make_token):
    with signed_in(client, make_token("u1")) as ws:
        ws.send_json({"type": "watch", "symbols": ["TCS", "NOPE", "INFY", "TCS", 7]})
        assert ws.receive_json() == {"type": "watching", "symbols": ["TCS", "INFY"]}
        # the current price of each watched symbol that has one (INFY has none yet)
        assert ws.receive_json() == {"type": "price", "symbol": "TCS", "ltp": 3900.0,
                                     "at": T0.isoformat()}
        client.portal.call(hub.publish_price, "HAL", 4010.0, T0)
        client.portal.call(hub.publish_price, "INFY", 1501.0, T0)
        assert ws.receive_json() == {"type": "price", "symbol": "INFY", "ltp": 1501.0,
                                     "at": T0.isoformat()}


def test_ws_watch_keeps_first_50(verifier, hub, make_token):
    service = StubService(universe=[f"S{i:02d}" for i in range(60)])
    service.prices = {}
    with _client(verifier, service, hub) as c:
        with signed_in(c, make_token("u1")) as ws:
            ws.send_json({"type": "watch", "symbols": ["NOPE"] + service.universe})
            assert ws.receive_json() == {"type": "watching", "symbols": service.universe[:50]}


@pytest.mark.parametrize("message", [{"type": "nope"}, {"type": "auth", "token": "x"},
                                     {"type": "watch", "symbols": "TCS"}, "hello"])
def test_ws_other_message_4400(client, make_token, hub, message):
    with signed_in(client, make_token("u1")) as ws:
        ws.send_json(message)
        assert closed_with(ws) == (4400, "Bad message")


def test_ws_user_gets_only_own_events(client, hub, make_token):
    with signed_in(client, make_token("u1")) as a, signed_in(client, make_token("u2")) as b:
        # u2's event goes out first: a's first message must still be u1's own.
        client.portal.call(hub.publish_user_events, {"u2": [{"type": "order", "n": 2}]})
        client.portal.call(hub.publish_user_events, {"u1": [{"type": "order", "n": 1}]})
        assert a.receive_json() == {"type": "order", "n": 1}
        assert b.receive_json() == {"type": "order", "n": 2}


def test_ws_closes_at_token_expiry(client, make_token, hub):
    with signed_in(client, make_token("u1", exp=2)) as ws:
        assert closed_with(ws) == (4401, "Token expired")
    assert hub._subs == set()


def test_ws_disconnect_user_closes_4403(client, make_token, hub):
    with signed_in(client, make_token("u1")) as ws:
        client.portal.call(hub.disconnect_user, "u1", 4403, "Account removed")
        assert closed_with(ws) == (4403, "Account removed")


def test_ws_close_is_idempotent(client, make_token, hub):
    with signed_in(client, make_token("u1")) as ws:
        (sub,) = hub._subs
        client.portal.call(sub.close, 4403, "Account removed")
        client.portal.call(sub.close, 4403, "Account removed")  # already closed: a no-op
        assert closed_with(ws) == (4403, "Account removed")
    client.portal.call(sub.close, 1000, "again")  # after the route has ended too
    assert hub._subs == set()


def test_ws_client_leaving_unregisters(client, make_token, hub):
    with signed_in(client, make_token("u1")):
        assert len(hub._subs) == 1
    assert hub._subs == set()


class FlipProfiles:
    """The first get() answers an enabled user; later ones answer `later` (an admin disabled or
    removed the account while the socket was signing in)."""

    def __init__(self, later):
        self.later = later
        self.calls = 0

    async def get(self, user_id: str):
        self.calls += 1
        return user(user_id) if self.calls == 1 else self.later


@pytest.mark.parametrize("later,reason", [(user("u1", disabled=True), "Account disabled"),
                                          (None, "Account not set up")])
def test_ws_profile_rechecked_after_joining_the_hub(verifier, service, hub, make_token,
                                                     later, reason):
    app = make_app(verifier, service=service, hub=hub)
    app.state.profiles = profiles = FlipProfiles(later)
    with TestClient(app) as c, signed_in(c, make_token("u1")) as ws:
        assert closed_with(ws) == (4403, reason)
    assert profiles.calls == 2 and hub._subs == set()
