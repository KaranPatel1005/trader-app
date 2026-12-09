"""Admin operations routes (settings, feed switch, lesson status, corporate actions, audit and
outages) on the real ExchangeService and the test database."""
import datetime as dt

import httpx2
import pytest
import pytest_asyncio

from backend.api.app import AppDeps, create_app
from backend.auth.tokens import Claims, InvalidToken
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.db.store import PgProfiles
from backend.service import ExchangeService
from backend.settings import Settings
from tests.db.helpers import failing_db, limit_buy, make_user, one
from tests.helpers import ist


class TokenIsUserId:
    def __init__(self):
        self.users: set[str] = set()

    def verify(self, token: str) -> Claims:
        if token not in self.users:
            raise InvalidToken("Invalid token")
        return Claims(sub=token, exp=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
                      email=None)


def build_client(conn, svc, hub):
    verifier = TokenIsUserId()
    db = ConnectionDatabase(conn)
    settings = Settings(_env_file=None, web_origin="https://learn.example.test")
    app = create_app(AppDeps(settings=settings, service=svc, verifier=verifier,
                             profiles=PgProfiles(db), db=db, hub=hub))
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    client = httpx2.AsyncClient(transport=transport, base_url="http://t")
    client.verifier = verifier
    return client


@pytest_asyncio.fixture
async def api(conn, svc, hub):
    async with build_client(conn, svc, hub) as client:
        yield client


@pytest.fixture
def boss(api, admin):
    api.verifier.users.add(admin)
    return {"Authorization": f"Bearer {admin}"}


def bearer(api, uid: str) -> dict:
    api.verifier.users.add(uid)
    return {"Authorization": f"Bearer {uid}"}


async def audits(conn, action):
    cur = await conn.execute("select actor::text, target, details from audit_log"
                             " where action = %s order by id", [action])
    return await cur.fetchall()


async def put_setting(api, boss, key, value):
    return await api.put(f"/admin/settings/{key}", json={"value": value}, headers=boss)


# --- access -------------------------------------------------------------------------------------

async def test_learner_cannot_use_admin_ops(api, learner):
    h = bearer(api, learner)
    for method, path in (("GET", "/admin/settings"), ("PUT", "/admin/settings/invite_days"),
                         ("GET", "/admin/feed"), ("POST", "/admin/feed"),
                         ("GET", "/admin/lessons"), ("PUT", "/admin/lessons/intro"),
                         ("POST", "/admin/corporate-actions"), ("GET", "/admin/audit"),
                         ("GET", "/admin/outages")):
        r = await api.request(method, path, headers=h, json={})
        assert (r.status_code, r.json()) == (403, {"detail": "Admins only"}), path


# --- settings -----------------------------------------------------------------------------------

async def test_get_settings_lists_every_key(api, boss):
    r = await api.get("/admin/settings", headers=boss)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"universe", "wallet_limits", "charges", "mis_times", "feed_enabled",
                         "invite_days"}
    assert body["mis_times"] == {"entry_cutoff": "15:00", "squareoff": "15:10"}
    assert body["feed_enabled"] is True and body["invite_days"] == 7


async def test_put_mis_times_while_open_409(api, svc, boss):
    r = await put_setting(api, boss, "mis_times", {"entry_cutoff": "15:00", "squareoff": "15:05"})
    assert (r.status_code, r.json()) == \
        (409, {"detail": "Change intraday times while the market is closed"})
    assert svc.session.squareoff == dt.time(15, 10)


async def test_put_mis_times_after_close_applies(api, svc, conn, clock, boss, admin):
    clock.set(ist("2026-12-08 16:00"))
    value = {"entry_cutoff": "15:00", "squareoff": "15:05"}
    r = await put_setting(api, boss, "mis_times", value)
    assert r.status_code == 200
    assert svc.session.squareoff == dt.time(15, 5)
    assert await one(conn, "select value from settings where key='mis_times'") == value
    assert await audits(conn, "settings.update") == [(admin, "mis_times", {"value": value})]
    assert (await api.get("/admin/settings", headers=boss)).json()["mis_times"] == value


async def test_put_universe_refuses_used_symbol(api, svc, boss, learner):
    await svc.place(learner, limit_buy("c1", "TCS", 10, 3850.0))
    fewer = [s for s in svc.settings.universe if s != "TCS"]
    r = await put_setting(api, boss, "universe", fewer)
    assert (r.status_code, r.json()) == (409, {"detail": "Still in use: TCS"})
    assert "TCS" in svc.settings.universe


async def test_put_invalid_setting_422(api, svc, conn, boss):
    r = await put_setting(api, boss, "invite_days", 31)
    assert (r.status_code, r.json()) == \
        (422, {"detail": "Invite days must be a whole number from 1 to 30"})
    r = await put_setting(api, boss, "feed_enabled", "no")
    assert (r.status_code, r.json()) == (422, {"detail": "feed_enabled must be true or false"})
    r = await put_setting(api, boss, "nope", 1)
    assert (r.status_code, r.json()) == (404, {"detail": "Unknown setting: nope"})
    r = await api.put("/admin/settings/invite_days", json={}, headers=boss)
    assert r.status_code == 422
    assert svc.settings.invite_days == 7
    assert await one(conn, "select count(*) from audit_log") == 0


async def test_put_wallet_limits_applies_live(api, svc, conn, clock, boss):
    limits = {"min": 20000, "max": 10000000, "presets": [50000]}
    r = await put_setting(api, boss, "wallet_limits", limits)
    assert r.status_code == 200
    assert svc.settings.wallet_limits.min == 20000
    uid = await make_user(conn, "fresh@x.test")  # disclaimer accepted, no wallet
    await store.set_disclaimer(conn, uid, clock.now())
    r = await api.post("/wallet", json={"amount": 15000.0}, headers=bearer(api, uid))
    assert (r.status_code, r.json()) == \
        (422, {"detail": "Amount must be between ₹20,000 and ₹1,00,00,000"})


async def test_put_feed_enabled_while_catching_up(conn, svc, clock, provider, hub, admin):
    clock.set(ist("2026-12-08 10:30") + dt.timedelta(seconds=20))
    again = ExchangeService(failing_db(ConnectionDatabase(conn)), clock, provider, hub)
    await again.start()
    assert again.catching_up
    async with build_client(conn, again, hub) as client:
        h = bearer(client, admin)
        r = await client.put("/admin/settings/feed_enabled", json={"value": False}, headers=h)
        assert r.status_code == 200
        assert again.feed_status()["enabled"] is False
        r = await client.put("/admin/settings/universe", json={"value": ["TCS"]}, headers=h)
        assert (r.status_code, r.json()) == (503, {"detail": "Practice exchange is catching up"})


# --- feed ---------------------------------------------------------------------------------------

async def test_feed_switch(api, svc, conn, boss, admin):
    r = await api.post("/admin/feed", json={"enabled": False}, headers=boss)
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert svc.feed_status()["enabled"] is False
    got = (await api.get("/admin/feed", headers=boss)).json()
    assert got == svc.feed_status() and got["enabled"] is False
    assert await audits(conn, "settings.update") == [(admin, "feed_enabled", {"value": False})]
    r = await api.post("/admin/feed", json={"enabled": "off"}, headers=boss)
    assert r.status_code == 422
    assert svc.feed_status()["enabled"] is False


# --- lessons ------------------------------------------------------------------------------------

async def test_lesson_status_flip_and_counts(api, conn, boss, admin, learner):
    other = await make_user(conn, "other@x.test")
    await conn.execute("insert into lesson_progress (user_id, lesson_slug, status) values"
                       " (%s, 'candles', 'done'), (%s, 'candles', 'done'),"
                       " (%s, 'orders-101', 'in_progress')", [learner, other, learner])
    got = (await api.get("/admin/lessons", headers=boss)).json()
    assert got == [{"lesson_slug": "candles", "status": "draft", "done_count": 2},
                   {"lesson_slug": "orders-101", "status": "draft", "done_count": 0}]

    r = await api.put("/admin/lessons/candles", json={"status": "reviewed"}, headers=boss)
    assert r.status_code == 200 and r.json()["status"] == "reviewed"
    r = await api.put("/admin/lessons/new-one", json={"status": "reviewed"}, headers=boss)
    assert r.status_code == 200
    r = await api.put("/admin/lessons/candles", json={"status": "draft"}, headers=boss)
    assert r.status_code == 200
    assert await one(conn, "select changed_by::text from lesson_status"
                           " where lesson_slug='candles'") == admin
    got = (await api.get("/admin/lessons", headers=boss)).json()
    assert got == [{"lesson_slug": "candles", "status": "draft", "done_count": 2},
                   {"lesson_slug": "new-one", "status": "reviewed", "done_count": 0},
                   {"lesson_slug": "orders-101", "status": "draft", "done_count": 0}]
    assert await audits(conn, "lesson.status") == [
        (admin, "candles", {"status": "reviewed"}), (admin, "new-one", {"status": "reviewed"}),
        (admin, "candles", {"status": "draft"})]


async def test_lesson_slug_and_status_validated(api, conn, boss):
    r = await api.put("/admin/lessons/Bad_Slug", json={"status": "draft"}, headers=boss)
    assert (r.status_code, r.json()) == (422, {"detail": "Invalid lesson slug"})
    r = await api.put(f"/admin/lessons/{'a' * 81}", json={"status": "draft"}, headers=boss)
    assert r.status_code == 422
    r = await api.put("/admin/lessons/ok", json={"status": "done"}, headers=boss)
    assert r.status_code == 422
    assert await one(conn, "select count(*) from lesson_status") == 0


# --- corporate actions --------------------------------------------------------------------------

def split_body(**kw) -> dict:
    return {"symbol": "TCS", "kind": "split", "ratio_num": 2, "ratio_den": 1,
            "ex_date": "2026-12-14", **kw}


async def test_corporate_action_applies_and_audits(api, svc, conn, clock, boss, admin, learner):
    await svc.place(learner, {**limit_buy("c1", "TCS", 4, 3900.0), "product": "CNC"})
    clock.advance(1)
    await svc.on_tick("TCS", 3899.0, clock.now())
    clock.set(ist("2026-12-11 16:00"))  # a Friday; the ex-date is Monday
    await svc.on_time()
    r = await api.post("/admin/corporate-actions", json=split_body(), headers=boss)
    assert r.status_code == 201
    body = r.json()
    assert body["holdings_changed"] == 1
    action = body["action"]
    assert (action["symbol"], action["kind"], action["ratio_num"], action["ratio_den"],
            action["ex_date"], action["applied_by"]) == ("TCS", "split", 2, 1, "2026-12-14", admin)
    assert svc.exchange.state.last_ticks["TCS"].ltp == 1949.5
    assert await one(conn, "select qty from holdings where user_id=%s and symbol='TCS'",
                     learner) == 8
    [(actor, target, details)] = await audits(conn, "corporate_action")
    assert (actor, target) == (admin, "TCS")
    assert details == {"kind": "split", "ratio_num": 2, "ratio_den": 1,
                       "ex_date": "2026-12-14", "holdings_changed": 1}


async def test_corporate_action_twice_for_the_same_date_is_refused(api, svc, conn, clock, boss,
                                                                  learner):
    """A resend after an offline error (or a second Confirm) must not double every holding."""
    await svc.place(learner, {**limit_buy("c1", "TCS", 4, 3900.0), "product": "CNC"})
    clock.advance(1)
    await svc.on_tick("TCS", 3899.0, clock.now())
    clock.set(ist("2026-12-11 16:00"))  # a Friday; the ex-date is Monday
    await svc.on_time()
    assert (await api.post("/admin/corporate-actions", json=split_body(),
                           headers=boss)).status_code == 201
    for body in (split_body(), split_body(kind="bonus", ratio_num=3, ratio_den=2)):
        r = await api.post("/admin/corporate-actions", json=body, headers=boss)
        assert r.status_code == 409
        assert r.json() == {"detail": "TCS already has a split recorded for 2026-12-14"}
    assert await one(conn, "select qty from holdings where user_id=%s and symbol='TCS'",
                     learner) == 8
    assert svc.exchange.state.last_ticks["TCS"].ltp == 1949.5
    assert await one(conn, "select count(*) from corporate_actions") == 1
    assert len(await audits(conn, "corporate_action")) == 1


async def test_corporate_ratio_out_of_range_422(api, conn, clock, boss):
    clock.set(ist("2026-12-11 16:00"))
    ratio = "Ratio must be two different whole numbers from 1 to 1000"
    for num, den in ((1001, 1), (2, 0), (1, 1)):
        r = await api.post("/admin/corporate-actions", json=split_body(ratio_num=num,
                                                                       ratio_den=den),
                           headers=boss)
        assert (r.status_code, r.json()) == (422, {"detail": ratio}), (num, den)
    for bad in ({"ratio_num": 2.5}, {"ratio_num": True}, {"ex_date": "monday"},
                {"symbol": None}):
        r = await api.post("/admin/corporate-actions", json=split_body(**bad), headers=boss)
        assert r.status_code == 422, bad
    assert await one(conn, "select count(*) from corporate_actions") == 0


async def test_corporate_action_refusals_are_plain(api, conn, clock, boss):
    clock.set(ist("2026-12-11 16:00"))
    r = await api.post("/admin/corporate-actions", json=split_body(symbol="NOPE"), headers=boss)
    assert (r.status_code, r.json()) == (404, {"detail": "Unknown symbol"})
    r = await api.post("/admin/corporate-actions", json=split_body(kind="merger"), headers=boss)
    assert (r.status_code, r.json()) == (422, {"detail": "Kind must be split or bonus"})
    r = await api.post("/admin/corporate-actions", json=split_body(ex_date="2026-12-15"),
                       headers=boss)
    assert (r.status_code, r.json()) == \
        (409, {"detail": "Apply this on the evening before the ex-date"})
    assert await one(conn, "select count(*) from corporate_actions") == 0


# --- audit and outages --------------------------------------------------------------------------

async def test_audit_lists_newest_first(api, conn, boss, admin):
    for days in (3, 4, 5):
        r = await put_setting(api, boss, "invite_days", days)
        assert r.status_code == 200
    got = (await api.get("/admin/audit", headers=boss)).json()
    assert [(a["action"], a["target"], a["details"]) for a in got] == [
        ("settings.update", "invite_days", {"value": 5}),
        ("settings.update", "invite_days", {"value": 4}),
        ("settings.update", "invite_days", {"value": 3})]
    assert got[0]["actor"] == admin
    two = (await api.get("/admin/audit?limit=2", headers=boss)).json()
    assert [a["details"]["value"] for a in two] == [5, 4]
    for bad in (0, 501):
        assert (await api.get(f"/admin/audit?limit={bad}", headers=boss)).status_code == 422


async def test_outages_list_newest_first(api, conn, boss):
    for day in (8, 9, 10):
        start = ist(f"2026-12-{day:02d} 10:00")
        await store.record_outage(conn, start, start + dt.timedelta(minutes=5), ["TCS"],
                                  None, None)
    got = (await api.get("/admin/outages?limit=2", headers=boss)).json()
    assert [dt.datetime.fromisoformat(o["started_at"]) for o in got] == \
        [ist("2026-12-10 10:00"), ist("2026-12-09 10:00")]
    assert got[0]["symbols"] == ["TCS"]
    assert len((await api.get("/admin/outages", headers=boss)).json()) == 3
