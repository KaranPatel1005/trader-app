"""SupabaseAdmin against httpx2.MockTransport: no network, no real Supabase."""
import json
import logging
import uuid

import httpx2
import pytest
from pydantic import SecretStr

from backend.auth.supabase_admin import AdminError, InviteLink, SupabaseAdmin

BASE = "https://p.supabase.co"
KEY = "sb_secret_x"
UID = "6f1c2a52-3c1e-4f39-9a57-3a0f1f0e2b11"


def make(handler) -> SupabaseAdmin:
    return SupabaseAdmin(BASE, SecretStr(KEY),
                         httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


async def test_generate_invite_sends_secret_as_apikey_only():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx2.Response(200, json={"id": UID.upper(),
                                          "action_link": "https://x/verify?t=1"})

    link = await make(handler).generate_invite("a@x.test", "A", "https://web.test/welcome")
    assert link == InviteLink(UID, "https://x/verify?t=1")  # the id comes back normalised
    assert seen["apikey"] == KEY and "authorization" not in seen
    assert seen["url"] == f"{BASE}/auth/v1/admin/generate_link"
    assert seen["body"] == {"type": "invite", "email": "a@x.test", "data": {"name": "A"},
                            "redirect_to": "https://web.test/welcome"}


async def test_client_default_authorization_header_is_not_sent():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx2.Response(200, json={"id": UID, "action_link": "https://x/v"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler),
                                headers={"Authorization": f"Bearer {KEY}"})
    await SupabaseAdmin(BASE, SecretStr(KEY), client).generate_invite("a@x.test", "A", None)
    assert "authorization" not in seen and seen["apikey"] == KEY


async def test_requests_use_a_10s_timeout():
    seen = {}

    def handler(req):
        seen.update(req.extensions["timeout"])
        return httpx2.Response(200, json={})

    await make(handler).set_banned(UID, True)
    assert seen == {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}


async def test_email_exists_maps_to_409():
    def handler(req):
        return httpx2.Response(422, json={"code": 422, "error_code": "email_exists",
                                          "msg": "A user with this email address has already"
                                                 " been registered"})

    with pytest.raises(AdminError) as e:
        await make(handler).generate_invite("a@x.test", "A", None)
    assert (e.value.status, e.value.message) == (409, "This email already has an account")


async def test_other_errors_hide_body(caplog):
    caplog.set_level(logging.DEBUG)

    def handler(req):
        return httpx2.Response(500, text="secret stuff")

    with pytest.raises(AdminError) as e:
        await make(handler).generate_invite("a@x.test", "A", None)
    assert (e.value.status, e.value.message) == (502, "Supabase admin call failed")
    assert "secret stuff" not in str(e.value) and "secret stuff" not in repr(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None
    assert "secret stuff" not in caplog.text and KEY not in caplog.text


async def test_other_422_is_502():
    def handler(req):
        return httpx2.Response(422, json={"error_code": "validation_failed", "msg": "bad"})

    with pytest.raises(AdminError) as e:
        await make(handler).generate_invite("a@x.test", "A", None)
    assert e.value.status == 502


async def test_network_error_is_502(caplog):
    caplog.set_level(logging.DEBUG)

    def handler(req):
        raise httpx2.ConnectError("connection refused secret stuff")

    with pytest.raises(AdminError) as e:
        await make(handler).delete_user(UID)
    assert (e.value.status, e.value.message) == (502, "Supabase admin call failed")
    assert "secret stuff" not in caplog.text


async def test_malformed_success_body_is_502():
    def handler(req):
        return httpx2.Response(200, json={"user": {"id": "u-1"}})

    with pytest.raises(AdminError) as e:
        await make(handler).generate_invite("a@x.test", "A", None)
    assert e.value.status == 502


@pytest.mark.parametrize("bad_id", ["u-1", "../users", 5, None, ""])
async def test_generate_invite_id_must_be_a_uuid(bad_id):
    def handler(req):
        return httpx2.Response(200, json={"id": bad_id, "action_link": "https://x/v"})

    with pytest.raises(AdminError) as e:
        await make(handler).generate_invite("a@x.test", "A", None)
    assert (e.value.status, e.value.message) == (502, "Supabase admin call failed")


async def test_delete_404_is_ok():
    seen = []

    def handler(req):
        seen.append((req.method, str(req.url)))
        return httpx2.Response(404, json={"error_code": "user_not_found"})

    await make(handler).delete_user(UID.upper())
    assert seen == [("DELETE", f"{BASE}/auth/v1/admin/users/{UID}")]


async def test_delete_other_error_is_502():
    with pytest.raises(AdminError) as e:
        await make(lambda req: httpx2.Response(500)).delete_user(UID)
    assert e.value.status == 502


async def test_set_banned_body():
    seen = []

    def handler(req):
        seen.append((req.method, str(req.url), json.loads(req.content)))
        return httpx2.Response(200, json={"id": UID})

    admin = make(handler)
    await admin.set_banned(UID, True)
    await admin.set_banned(uuid.UUID(UID), False)
    url = f"{BASE}/auth/v1/admin/users/{UID}"
    assert seen == [("PUT", url, {"ban_duration": "876000h"}),
                    ("PUT", url, {"ban_duration": "none"})]


async def test_user_id_must_be_a_uuid():
    def handler(req):  # pragma: no cover - never reached
        raise AssertionError("no request expected")

    with pytest.raises(ValueError):
        await make(handler).delete_user("../settings")


def test_key_and_link_stay_out_of_reprs():
    admin = SupabaseAdmin(BASE, SecretStr(KEY))
    link = InviteLink("u-1", "https://x/verify?token=abc")
    assert KEY not in repr(admin) and KEY not in repr(vars(admin))
    assert "token=abc" not in repr(link)
