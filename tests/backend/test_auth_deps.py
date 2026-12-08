import datetime as dt

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend.auth.deps import User, current_user, require_admin

USERS = {
    "learner": User(id="learner", email="l@example.com", name="Lena", role="learner",
                    disabled=False, disclaimer_accepted_at=None),
    "admin": User(id="admin", email="a@example.com", name="Ada", role="super_admin", disabled=False,
                  disclaimer_accepted_at=dt.datetime(2026, 12, 8, 4, 30, tzinfo=dt.UTC)),
    **{f"role-{r}": User(id=f"role-{r}", email=None, name=None, role=r, disabled=False,
                          disclaimer_accepted_at=None) for r in ("admin", "Super_Admin", "")},
    "disabled": User(id="disabled", email="d@example.com", name="Dee", role="learner",
                     disabled=True, disclaimer_accepted_at=None),
}


class DictProfiles:
    async def get(self, user_id: str) -> User | None:
        return USERS.get(user_id)


@pytest.fixture
def client(verifier):
    app = FastAPI()
    app.state.verifier = verifier
    app.state.profiles = DictProfiles()

    @app.get("/who")
    async def who(user: User = Depends(current_user)):
        return {"id": user.id}

    @app.get("/admin")
    async def admin(user: User = Depends(require_admin)):
        return {"id": user.id}

    with TestClient(app) as c:
        yield c


@pytest.fixture
def token_for(make_token):
    return lambda sub, **claims: {"Authorization": f"Bearer {make_token(sub, **claims)}"}


def _is_401(r):
    return (r.status_code == 401 and r.json()["detail"] == "Not signed in"
            and r.headers["www-authenticate"] == "Bearer")


def test_no_header_401(client):
    r = client.get("/who")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert r.json()["detail"] == "Not signed in"


@pytest.mark.parametrize("value", ["Basic abc", "Bearer", "Bearer ", "Bearer a.b.c", "token"])
def test_bad_header_401(client, value):
    assert _is_401(client.get("/who", headers={"Authorization": value}))


def test_expired_token_401(client, token_for):
    assert _is_401(client.get("/who", headers=token_for("learner", exp=-60)))


def test_learner_ok(client, token_for):
    r = client.get("/who", headers=token_for("learner"))
    assert r.status_code == 200 and r.json() == {"id": "learner"}


def test_bearer_scheme_case_insensitive(client, make_token):
    r = client.get("/who", headers={"Authorization": f"bearer {make_token('learner')}"})
    assert r.status_code == 200


def test_disabled_user_403(client, token_for):
    r = client.get("/who", headers=token_for("disabled"))
    assert r.status_code == 403 and r.json()["detail"] == "Account disabled"


def test_missing_profile_403(client, token_for):
    r = client.get("/who", headers=token_for("ghost"))
    assert r.status_code == 403 and r.json()["detail"] == "Account not set up"


def test_learner_not_admin(client, token_for):
    r = client.get("/admin", headers=token_for("learner"))
    assert r.status_code == 403 and r.json()["detail"] == "Admins only"


def test_disabled_admin_check_runs_first(client, token_for):
    assert client.get("/admin", headers=token_for("disabled")).json()["detail"] == "Account disabled"


def test_admin_no_token_401(client):
    assert _is_401(client.get("/admin"))


def test_admin_ok(client, token_for):
    r = client.get("/admin", headers=token_for("admin"))
    assert r.status_code == 200 and r.json() == {"id": "admin"}


@pytest.mark.parametrize("sub", ["role-admin", "role-Super_Admin", "role-"])
def test_other_roles_not_admin(client, token_for, sub):
    r = client.get("/admin", headers=token_for(sub))
    assert r.status_code == 403 and r.json()["detail"] == "Admins only"
