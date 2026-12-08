"""Admin invite and user routes on the real ExchangeService and the test database. Supabase is
a fake (or the real SupabaseAdmin over httpx2.MockTransport); nothing calls a real endpoint."""
import datetime as dt
import logging
import uuid

import httpx2
import pytest
import pytest_asyncio
from pydantic import SecretStr

from backend.api.app import AppDeps, create_app
from backend.auth.supabase_admin import AdminError, InviteLink, SupabaseAdmin
from backend.auth.tokens import Claims, InvalidToken
from backend.bootstrap_admin import run as bootstrap
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.db.store import PgProfiles
from backend.settings import Settings
from tests.db.helpers import make_user, one

WEB_ORIGIN = "https://learn.example.test"


class TokenIsUserId:
    def __init__(self):
        self.users: set[str] = set()

    def verify(self, token: str) -> Claims:
        if token not in self.users:
            raise InvalidToken("Invalid token")
        return Claims(sub=token, exp=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
                      email=None)


class FakeAdmin:
    """Stands in for SupabaseAdmin: generate_invite inserts (or reuses) an auth.users row,
    delete_user deletes it, set_banned records the call. `fail` makes every call raise it, or
    only the calls named in `fail_only` when that is set. `on_generate(uid)` runs just before
    generate_invite returns (to simulate a concurrent request)."""

    def __init__(self, conn):
        self.conn = conn
        self.calls: list[tuple] = []
        self.fail: Exception | None = None
        self.fail_only: set[str] | None = None
        self.on_generate = None

    def _check(self) -> None:
        if self.fail is not None and (self.fail_only is None
                                      or self.calls[-1][0] in self.fail_only):
            raise self.fail

    async def generate_invite(self, email, name, redirect_to):
        self.calls.append(("generate_invite", email, name, redirect_to))
        self._check()
        uid = await one(self.conn, "select id::text from auth.users where email = %s", email)
        if uid is None:
            uid = str(uuid.uuid4())
            await self.conn.execute(
                "insert into auth.users (id, aud, role, email, created_at, updated_at)"
                " values (%s, 'authenticated', 'authenticated', %s, now(), now())", [uid, email])
        if self.on_generate is not None:
            await self.on_generate(uid)
        return InviteLink(uid, f"https://p.supabase.co/auth/v1/verify?token=tok-{uid}")

    async def delete_user(self, user_id):
        self.calls.append(("delete_user", str(user_id)))
        self._check()
        await self.conn.execute("delete from auth.users where id = %s", [str(user_id)])

    async def set_banned(self, user_id, banned):
        self.calls.append(("set_banned", str(user_id), banned))
        self._check()


def build_client(conn, svc, hub, admin):
    verifier = TokenIsUserId()
    db = ConnectionDatabase(conn)
    settings = Settings(_env_file=None, web_origin=WEB_ORIGIN)
    app = create_app(AppDeps(settings=settings, service=svc, verifier=verifier,
                             profiles=PgProfiles(db), db=db, hub=hub, admin=admin))
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    client = httpx2.AsyncClient(transport=transport, base_url="http://t")
    client.verifier = verifier
    return client


@pytest.fixture
def fake(conn):
    return FakeAdmin(conn)


@pytest_asyncio.fixture
async def api(conn, svc, hub, fake):
    async with build_client(conn, svc, hub, fake) as client:
        yield client


@pytest.fixture
def boss(api, admin):
    api.verifier.users.add(admin)
    return {"Authorization": f"Bearer {admin}"}


async def audits(conn, action):
    cur = await conn.execute("select actor::text, target, details from audit_log"
                             " where action = %s order by id", [action])
    return await cur.fetchall()


async def invite(api, boss, email="new@x.test", name="New Learner"):
    return await api.post("/admin/invites", json={"name": name, "email": email}, headers=boss)


# --- invites ------------------------------------------------------------------------------------

async def test_create_invite_then_fresh_link(api, conn, boss, admin, fake, clock, caplog):
    caplog.set_level(logging.DEBUG)
    r = await invite(api, boss)
    assert r.status_code == 201
    body = r.json()
    inv = body["invite"]
    uid = inv["user_id"]
    assert body["link"] == f"https://p.supabase.co/auth/v1/verify?token=tok-{uid}"
    assert fake.calls == [("generate_invite", "new@x.test", "New Learner",
                           f"{WEB_ORIGIN}/welcome")]
    assert (inv["email"], inv["name"], inv["role"], inv["revoked"], inv["expired"]) == \
        ("new@x.test", "New Learner", "learner", False, False)
    assert dt.datetime.fromisoformat(inv["expires_at"]) == clock.now() + dt.timedelta(days=7)
    profile = await store.get_profile(conn, uid)
    assert (profile.name, profile.email, profile.role) == ("New Learner", "new@x.test", "learner")
    assert await one(conn, "select created_by::text from profiles where id = %s", uid) == admin

    [(actor, target, details)] = await audits(conn, "invite.create")
    assert actor == admin and target == inv["id"]
    assert details == {"email": "new@x.test", "name": "New Learner", "invite_id": inv["id"]}
    assert "tok-" not in str(details)

    listed = (await api.get("/admin/invites", headers=boss)).json()
    assert [(i["id"], i["expired"]) for i in listed] == [(inv["id"], False)]

    r = await api.post(f"/admin/invites/{inv['id']}/link", headers=boss)
    assert (r.status_code, r.json()) == (200, {"link": body["link"]})
    assert fake.calls[-1] == ("generate_invite", "new@x.test", "New Learner",
                              f"{WEB_ORIGIN}/welcome")
    assert all("tok-" not in str(d) for _, _, d in await audits(conn, "invite.link"))
    assert "tok-" not in caplog.text


async def test_fresh_link_refused_for_expired_revoked_or_accepted(api, conn, boss, clock):
    expired = (await invite(api, boss, "late@x.test")).json()["invite"]
    clock.advance(8 * 86400)
    listed = (await api.get("/admin/invites", headers=boss)).json()
    assert [i["expired"] for i in listed if i["id"] == expired["id"]] == [True]
    r = await api.post(f"/admin/invites/{expired['id']}/link", headers=boss)
    assert (r.status_code, r.json()) == (409, {"detail": "Invite is no longer valid"})

    accepted = (await invite(api, boss, "done@x.test")).json()["invite"]
    await store.set_disclaimer(conn, accepted["user_id"], clock.now())
    r = await api.post(f"/admin/invites/{accepted['id']}/link", headers=boss)
    assert r.status_code == 409
    revoked = (await invite(api, boss, "gone@x.test")).json()["invite"]
    await api.delete(f"/admin/invites/{revoked['id']}", headers=boss)
    r = await api.post(f"/admin/invites/{revoked['id']}/link", headers=boss)
    assert r.status_code == 409
    listed = {i["id"] for i in (await api.get("/admin/invites", headers=boss)).json()}
    assert accepted["id"] not in listed and revoked["id"] not in listed

    r = await api.post(f"/admin/invites/{uuid.uuid4()}/link", headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "Invite not found"})


async def test_invite_db_failure_deletes_created_user(api, conn, boss, fake, svc):
    await conn.execute("create function public.test_boom() returns trigger language plpgsql"
                       " as $$ begin raise exception 'boom'; end $$")
    await conn.execute("create trigger test_boom before insert on invites"
                       " for each row execute function public.test_boom()")
    r = await invite(api, boss, "fail@x.test")
    assert (r.status_code, r.json()) == (500, {"detail": "Internal error"})
    created = fake.calls[0]
    assert created[0] == "generate_invite"
    assert fake.calls[1][0] == "delete_user"
    assert await one(conn, "select count(*) from auth.users where email = 'fail@x.test'") == 0
    assert await one(conn, "select count(*) from profiles where email = 'fail@x.test'") == 0


async def test_double_submitted_invite_409_keeps_the_first_user(api, conn, boss, admin, fake):
    async def first_request_commits(uid):  # the other request wins the race meanwhile
        await conn.execute(
            "insert into invites (email, name, user_id, created_by, expires_at)"
            " values ('race@x.test', 'Race', %s, %s, now() + interval '7 days')", [uid, admin])

    fake.on_generate = first_request_commits
    r = await invite(api, boss, "race@x.test", "Race")
    assert (r.status_code, r.json()) == (409, {"detail": "An invite for this email is already"
                                                         " pending"})
    assert not any(c[0] == "delete_user" for c in fake.calls)
    assert await one(conn, "select count(*) from auth.users where email = 'race@x.test'") == 1
    assert await one(conn, "select count(*) from invites where email = 'race@x.test'") == 1


async def test_failed_cleanup_does_not_mask_the_original_error(api, conn, boss, fake, caplog):
    await conn.execute("create function public.test_boom() returns trigger language plpgsql"
                       " as $$ begin raise exception 'boom'; end $$")
    await conn.execute("create trigger test_boom before insert on invites"
                       " for each row execute function public.test_boom()")
    fake.fail, fake.fail_only = RuntimeError("cleanup broke"), {"delete_user"}
    r = await invite(api, boss, "mask@x.test")
    assert (r.status_code, r.json()) == (500, {"detail": "Internal error"})
    assert fake.calls[-1][0] == "delete_user"
    assert "unhandled error on POST /admin/invites: RaiseException" in caplog.text
    assert "could not clean up the auth user of a failed invite: RuntimeError" in caplog.text


async def test_non_uuid_path_id_422(api, boss):
    for method, path in (("post", "/admin/invites/nope/link"), ("delete", "/admin/invites/1"),
                         ("get", "/admin/users/x"), ("post", "/admin/users/x/disable"),
                         ("post", "/admin/users/x/enable"), ("delete", "/admin/users/x"),
                         ("post", "/admin/users/x/wallet/reset")):
        r = await api.request(method.upper(), path, headers=boss, json={"amount": 50000})
        assert r.status_code == 422, path


async def test_duplicate_pending_invite_409(api, conn, boss, fake):
    assert (await invite(api, boss, "dup@x.test")).status_code == 201
    calls = len(fake.calls)
    r = await invite(api, boss, "DUP@x.test")
    assert (r.status_code, r.json()) == (409, {"detail": "An invite for this email is already"
                                                         " pending"})
    assert len(fake.calls) == calls  # checked before Supabase is asked


async def test_email_exists_from_supabase_is_409(api, boss, fake):
    fake.fail = AdminError(409, "This email already has an account")
    r = await invite(api, boss, "taken@x.test")
    assert (r.status_code, r.json()) == (409, {"detail": "This email already has an account"})


async def test_invite_body_validated(api, boss, fake):
    for body in ({"name": "", "email": "a@x.test"}, {"name": "A", "email": "not-an-email"},
                 {"name": "A"}):
        r = await api.post("/admin/invites", json=body, headers=boss)
        assert r.status_code == 422, body
    assert fake.calls == []


async def test_revoke_deletes_unaccepted_user(api, conn, boss, admin, fake):
    inv = (await invite(api, boss, "rev@x.test")).json()["invite"]
    r = await api.delete(f"/admin/invites/{inv['id']}", headers=boss)
    assert r.status_code == 200 and r.json()["revoked"] is True
    assert ("delete_user", inv["user_id"]) in fake.calls
    assert await one(conn, "select count(*) from auth.users where id = %s", inv["user_id"]) == 0
    assert await store.get_profile(conn, inv["user_id"]) is None
    cur = await conn.execute("select revoked, user_id from invites where id = %s", [inv["id"]])
    assert await cur.fetchone() == (True, None)  # the row survives, user_id set null
    [(actor, target, details)] = await audits(conn, "invite.revoke")
    assert actor == admin and target == inv["id"] and details["email"] == "rev@x.test"
    # the email can be invited again
    assert (await invite(api, boss, "rev@x.test")).status_code == 201


async def test_revoke_closes_the_deleted_users_websockets(api, conn, boss, fake, hub):
    inv = (await invite(api, boss, "ws@x.test")).json()["invite"]
    closed = []

    async def send(message):
        return None

    async def close(code, reason):
        closed.append((code, reason))

    hub.connect(inv["user_id"], send).close = close
    assert (await api.delete(f"/admin/invites/{inv['id']}", headers=boss)).status_code == 200
    assert closed == [(4403, "Account removed")]


async def test_cannot_revoke_an_invite_for_yourself(api, conn, boss, admin, fake):
    inv = (await invite(api, boss, "me-too@x.test")).json()["invite"]
    await conn.execute("update invites set user_id = %s where id = %s", [admin, inv["id"]])
    fake.calls.clear()
    r = await api.delete(f"/admin/invites/{inv['id']}", headers=boss)
    assert (r.status_code, r.json()) == (409, {"detail": "You cannot change your own account here"})
    assert fake.calls == []
    assert await one(conn, "select revoked from invites where id = %s", inv["id"]) is False
    assert await store.get_profile(conn, admin) is not None


async def test_revoke_keeps_an_accepted_user(api, conn, boss, fake, clock):
    inv = (await invite(api, boss, "kept@x.test")).json()["invite"]
    await store.set_disclaimer(conn, inv["user_id"], clock.now())
    assert (await api.delete(f"/admin/invites/{inv['id']}", headers=boss)).status_code == 200
    assert not any(c[0] == "delete_user" for c in fake.calls)
    assert await store.get_profile(conn, inv["user_id"]) is not None


async def test_revoke_supabase_failure_502_and_repeatable(api, conn, boss, fake):
    inv = (await invite(api, boss, "retry@x.test")).json()["invite"]
    fake.fail = AdminError(502, "Supabase admin call failed")
    r = await api.delete(f"/admin/invites/{inv['id']}", headers=boss)
    assert (r.status_code, r.json()) == (502, {"detail": "Supabase admin call failed"})
    assert await one(conn, "select revoked from invites where id = %s", inv["id"]) is False
    fake.fail = None
    assert (await api.delete(f"/admin/invites/{inv['id']}", headers=boss)).status_code == 200
    assert await one(conn, "select revoked from invites where id = %s", inv["id"]) is True


async def test_supabase_error_body_never_reaches_api_or_logs(conn, svc, hub, admin, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(req):
        return httpx2.Response(500, text="secret stuff sb_secret_leak")

    real = SupabaseAdmin("https://p.supabase.co", SecretStr("sb_secret_abc"),
                         httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    async with build_client(conn, svc, hub, real) as client:
        client.verifier.users.add(admin)
        r = await client.post("/admin/invites", json={"name": "A", "email": "a@x.test"},
                              headers={"Authorization": f"Bearer {admin}"})
    assert (r.status_code, r.json()) == (502, {"detail": "Supabase admin call failed"})
    for text in ("secret stuff", "sb_secret_leak", "sb_secret_abc"):
        assert text not in r.text and text not in caplog.text


# --- users --------------------------------------------------------------------------------------

async def test_learner_cannot_use_admin_routes(api, learner):
    api.verifier.users.add(learner)
    auth = {"Authorization": f"Bearer {learner}"}
    some = uuid.uuid4()
    for method, path in (("GET", "/admin/invites"), ("POST", "/admin/invites"),
                         ("POST", f"/admin/invites/{some}/link"),
                         ("DELETE", f"/admin/invites/{some}"), ("GET", "/admin/users"),
                         ("GET", f"/admin/users/{some}"), ("POST", f"/admin/users/{some}/disable"),
                         ("POST", f"/admin/users/{some}/enable"),
                         ("DELETE", f"/admin/users/{some}"),
                         ("POST", f"/admin/users/{some}/wallet/reset")):
        r = await api.request(method, path, headers=auth,
                              json={"name": "A", "email": "a@x.test", "amount": 50000})
        assert (r.status_code, r.json()) == (403, {"detail": "Admins only"}), path
    r = await api.get("/admin/users")
    assert r.status_code == 401


async def test_list_and_detail_users(api, conn, boss, admin, learner, svc):
    order = {"client_order_id": "c-1", "symbol": "TCS", "side": "BUY", "product": "MIS",
             "type": "LIMIT", "qty": 2, "limit_price": 3800.0}
    row, _ = await svc.place(learner, order)
    await svc.cancel(learner, row["id"])
    await svc.reset_wallet(learner, 50000)
    await svc.place(learner, {**order, "client_order_id": "c-2"})
    await conn.execute("insert into lesson_progress (user_id, lesson_slug, status)"
                       " values (%s, 'basics', 'done')", [learner])

    users = {u["id"]: u for u in (await api.get("/admin/users", headers=boss)).json()}
    me = users[learner]
    assert (me["email"], me["role"], me["reset_count"], me["open_orders"]) == \
        ("learner@x.test", "learner", 1, 1)
    assert me["active_wallet"]["start_amount"] == 50000
    assert 0 < me["active_wallet"]["free_cash"] < me["active_wallet"]["cash"] == 50000
    assert users[admin]["active_wallet"] is None and users[admin]["role"] == "super_admin"

    r = await api.get(f"/admin/users/{learner}", headers=boss)
    body = r.json()
    assert r.status_code == 200 and body["profile"]["id"] == learner
    assert len(body["wallets"]) == 2 and [o["client_order_id"] for o in body["orders"]] == \
        ["c-2", "c-1"]
    assert body["positions"] == [] and body["holdings"] == []
    assert [(p["lesson_slug"], p["status"]) for p in body["lesson_progress"]] == \
        [("basics", "done")]
    r = await api.get(f"/admin/users/{uuid.uuid4()}", headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "User not found"})


async def test_disable_disconnects_ws_and_blocks_api(api, conn, boss, admin, learner, hub, fake):
    closed = []

    async def send(message):
        return None

    async def close(code, reason):
        closed.append((code, reason))

    sub = hub.connect(learner, send)
    sub.close = close
    api.verifier.users.add(learner)
    auth = {"Authorization": f"Bearer {learner}"}
    assert (await api.get("/me", headers=auth)).status_code == 200

    r = await api.post(f"/admin/users/{learner}/disable", headers=boss)
    assert r.status_code == 200 and r.json()["disabled"] is True
    assert closed == [(4403, "Account disabled")]
    assert ("set_banned", learner, True) in fake.calls
    r = await api.get("/me", headers=auth)
    assert (r.status_code, r.json()) == (403, {"detail": "Account disabled"})
    assert [(a, t) for a, t, _ in await audits(conn, "user.disable")] == [(admin, learner)]

    r = await api.post(f"/admin/users/{learner}/enable", headers=boss)
    assert r.status_code == 200 and r.json()["disabled"] is False
    assert fake.calls[-1] == ("set_banned", learner, False)
    assert (await api.get("/me", headers=auth)).status_code == 200
    assert len(await audits(conn, "user.enable")) == 1

    r = await api.post(f"/admin/users/{uuid.uuid4()}/disable", headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "User not found"})


async def test_cannot_disable_self(api, conn, boss, admin, fake):
    for method, path in (("POST", f"/admin/users/{admin}/disable"),
                         ("POST", f"/admin/users/{admin}/enable"),
                         ("DELETE", f"/admin/users/{admin}")):
        r = await api.request(method, path, headers=boss)
        assert (r.status_code, r.json()) == \
            (409, {"detail": "You cannot change your own account here"}), path
    assert fake.calls == []
    assert (await store.get_profile(conn, admin)).disabled is False


async def test_delete_user_removes_from_engine_and_db(api, conn, boss, admin, learner, svc,
                                                      fake):
    order = {"client_order_id": "c-1", "symbol": "TCS", "side": "BUY", "product": "MIS",
             "type": "LIMIT", "qty": 1, "limit_price": 3800.0}
    await svc.place(learner, order)
    fake.fail, fake.fail_only = AdminError(502, "Supabase admin call failed"), {"delete_user"}
    r = await api.delete(f"/admin/users/{learner}", headers=boss)
    assert (r.status_code, r.json()) == (502, {"detail": "Supabase admin call failed"})
    assert fake.calls[0] == ("set_banned", learner, True)  # banned before anything else
    assert svc._wallet_of(learner) is None  # the engine removal already happened
    assert await one(conn, "select status from orders where user_id = %s", learner) == \
        "CANCELLED"
    assert (await store.get_profile(conn, learner)).disabled is True  # cannot sign in again

    fake.fail = None
    r = await api.delete(f"/admin/users/{learner}", headers=boss)
    assert r.status_code == 200
    assert fake.calls[-1] == ("delete_user", learner)
    assert await one(conn, "select count(*) from auth.users where id = %s", learner) == 0
    assert await store.get_profile(conn, learner) is None
    assert await one(conn, "select count(*) from wallets where user_id = %s", learner) == 0
    assert [a for a, _, _ in await audits(conn, "user.remove")] == [admin, admin]
    r = await api.delete(f"/admin/users/{learner}", headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "User not found"})


async def test_delete_user_ban_failure_leaves_user_disabled_in_engine(api, conn, boss, learner,
                                                                      svc, fake):
    fake.fail = AdminError(502, "Supabase admin call failed")
    r = await api.delete(f"/admin/users/{learner}", headers=boss)
    assert r.status_code == 502
    assert (await store.get_profile(conn, learner)).disabled is True
    assert svc._wallet_of(learner) is not None  # nothing removed yet; a repeat finishes it
    fake.fail = None
    assert (await api.delete(f"/admin/users/{learner}", headers=boss)).status_code == 200
    assert svc._wallet_of(learner) is None


async def test_delete_user_revokes_their_open_invites(api, conn, boss, admin, fake):
    inv = (await invite(api, boss, "invited@x.test")).json()["invite"]
    r = await api.delete(f"/admin/users/{inv['user_id']}", headers=boss)
    assert r.status_code == 200
    cur = await conn.execute("select revoked, user_id from invites where id = %s", [inv["id"]])
    assert await cur.fetchone() == (True, None)
    [(actor, target, details)] = await audits(conn, "invite.revoke")
    assert (actor, target, details["email"]) == (admin, inv["id"], "invited@x.test")
    assert (await invite(api, boss, "invited@x.test")).status_code == 201  # not blocked


async def test_admin_resets_wallet_for_user_with_audit(api, conn, boss, admin, learner):
    r = await api.post(f"/admin/users/{learner}/wallet/reset", json={"amount": 25000},
                       headers=boss)
    assert r.status_code == 200 and r.json()["start_amount"] == 25000
    [(actor, target, details)] = await audits(conn, "wallet.reset")
    assert (actor, target, details["amount"]) == (admin, learner, 25000)
    r = await api.post(f"/admin/users/{learner}/wallet/reset", json={"amount": 5},
                       headers=boss)
    assert r.status_code == 422
    r = await api.post(f"/admin/users/{uuid.uuid4()}/wallet/reset", json={"amount": 25000},
                       headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "User not found"})


# --- bootstrap CLI ------------------------------------------------------------------------------

async def test_bootstrap_creates_super_admin_invite(conn, fake, clock, capsys):
    db = ConnectionDatabase(conn)
    code = await bootstrap(db, fake, email="Owner@x.test", name="Owner",
                           redirect_to="https://web.test/welcome", again=False, now=clock.now())
    assert code == 0
    uid = await one(conn, "select user_id::text from invites where email = 'owner@x.test'")
    assert (await store.get_profile(conn, uid)).role == "super_admin"
    assert await one(conn, "select role from invites where user_id = %s", uid) == "super_admin"
    assert fake.calls[0] == ("generate_invite", "owner@x.test", "Owner",
                             "https://web.test/welcome")
    out = capsys.readouterr().out.splitlines()
    expires = clock.now() + dt.timedelta(days=7)
    assert out[0] == f"https://p.supabase.co/auth/v1/verify?token=tok-{uid}" and len(out) == 2
    assert dt.datetime.fromisoformat(out[1].removeprefix("Expires: ")) == expires


async def test_bootstrap_refuses_when_super_admin_exists(conn, fake, clock, admin, capsys):
    db = ConnectionDatabase(conn)
    code = await bootstrap(db, fake, email="two@x.test", name="Two",
                           redirect_to="https://web.test/welcome", again=False, now=clock.now())
    assert code == 1 and fake.calls == []
    assert "super_admin already exists" in capsys.readouterr().err
    code = await bootstrap(db, fake, email="two@x.test", name="Two",
                           redirect_to="https://web.test/welcome", again=True, now=clock.now())
    assert code == 0


async def test_bootstrap_again_reissues_a_lapsed_owner_link(conn, fake, clock, capsys):
    db = ConnectionDatabase(conn)
    args = dict(name="Owner", redirect_to="https://web.test/welcome")
    assert await bootstrap(db, fake, email="owner@x.test", again=False, now=clock.now(),
                           **args) == 0
    first_uid = await one(conn, "select user_id::text from invites")
    clock.advance(8 * 86400)  # the first link lapsed
    capsys.readouterr()

    # without --again everything is refused, whatever the email
    for email in ("owner@x.test", "other@x.test"):
        assert await bootstrap(db, fake, email=email, again=False, now=clock.now(),
                               **args) == 1
    assert "super_admin already exists" in capsys.readouterr().err

    # the auth user changed at Supabase meanwhile: the invite follows it
    await conn.execute("update auth.users set email = 'old@x.test' where id = %s", [first_uid])
    calls = len(fake.calls)
    assert await bootstrap(db, fake, email="Owner@x.test", again=True, now=clock.now(),
                           **args) == 0
    assert fake.calls[calls] == ("generate_invite", "owner@x.test", "Owner",
                                 "https://web.test/welcome")
    cur = await conn.execute("select user_id::text, expires_at from invites")
    [(uid, expires_at)] = await cur.fetchall()  # no second invite row
    assert uid != first_uid and expires_at == clock.now() + dt.timedelta(days=7)
    assert (await store.get_profile(conn, uid)).role == "super_admin"
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"https://p.supabase.co/auth/v1/verify?token=tok-{uid}"
    assert dt.datetime.fromisoformat(out[1].removeprefix("Expires: ")) == expires_at
    [(actor, _, details)] = await audits(conn, "invite.link")
    assert actor is None and "tok-" not in str(details)
