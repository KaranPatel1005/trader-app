"""GrowwSession: the daily TOTP login. Fakes stand in for the Keychain, the TOTP code and the SDK."""
import asyncio
import datetime as dt
import logging
import threading

import pytest
from pydantic import SecretStr

from backend.clock import ManualClock
from backend.market import groww_client
from backend.market.groww_client import PricesOnlyClient
from backend.market.groww_session import (DAILY_ATTEMPT_CAP, OFF_WINDOW_CAP, GrowwSession,
                                          default_totp)
from backend.market.provider import NotLoggedIn, ProviderUnavailable
from engine.calendar import SessionClock, load_holidays
from engine.core import IST

TOKEN = "tok-s3cr3t-eyJhb.cd.ef"
SECRET = "JBSWY3DPEHPK3PXP-s3cr3t"


def at(day: int, hh: int, mm: int, month: int = 12) -> dt.datetime:
    return dt.datetime(2026, month, day, hh, mm, tzinfo=IST)


class FakeRead:
    def __init__(self):
        self.calls = []

    def __call__(self, account: str) -> SecretStr:
        self.calls.append(account)
        return SecretStr({"totp_token": TOKEN, "totp_secret": SECRET}[account])


class FakeLogin:
    def __init__(self, fail: Exception | None = None, delay: float = 0.0):
        self.calls = []
        self.fail = fail
        self.delay = delay

    def __call__(self, token: SecretStr, code: str):
        self.calls.append((token.get_secret_value(), code))
        if self.delay:
            import time
            time.sleep(self.delay)
        if self.fail is not None:
            raise self.fail
        return object()


def fake_totp(secret: SecretStr) -> str:
    assert secret.get_secret_value() == SECRET
    return "123456"


def make(start: dt.datetime, login: FakeLogin | None = None, enabled=lambda: True, **kw):
    clock = ManualClock(start)
    read = kw.pop("read", None) or FakeRead()
    login = login or FakeLogin()
    session = GrowwSession(clock, SessionClock(load_holidays()), enabled,
                           read=read, login=login, totp=kw.pop("totp", fake_totp), **kw)
    return session, clock, read, login


async def test_due_at_0845_on_trading_day_only():
    session, clock, _, _ = make(at(8, 8, 44))            # Tuesday
    assert session.due(at(8, 8, 44)) is False
    assert session.due(at(8, 8, 45)) is True
    assert session.due(at(12, 8, 45)) is False           # Saturday
    assert session.due(at(25, 9, 0)) is False            # Christmas


async def test_login_reads_two_keychain_items_and_totp():
    session, clock, read, login = make(at(8, 9, 0))
    assert await session.ensure_login() is True
    assert read.calls == ["totp_token", "totp_secret"]
    assert login.calls == [(TOKEN, "123456")]
    assert session.status()["logged_in"] is True
    assert session.status()["logged_in_at"] == at(8, 9, 0).isoformat()


async def test_on_demand_login_before_0845_and_retry_spacing():
    login = FakeLogin(fail=RuntimeError("down"))
    session, clock, _, _ = make(at(8, 7, 0), login)
    with pytest.raises(NotLoggedIn, match="Price feed not logged in"):
        await session.client()
    assert len(login.calls) == 1
    clock.set(at(8, 7, 3))
    with pytest.raises(NotLoggedIn):
        await session.client()
    assert len(login.calls) == 1
    st = session.status()
    assert st["next_try_at"] == at(8, 7, 5).isoformat()
    assert st["last_error"] == "RuntimeError"
    assert st["message"] == "Price feed not logged in"
    clock.set(at(8, 7, 5))
    login.fail = None
    assert await session.client() is not None
    assert len(login.calls) == 2
    assert session.status()["next_try_at"] is None
    assert session.status()["message"] is None


async def test_token_dropped_at_0600_and_no_double_login():
    session, clock, _, login = make(at(8, 8, 45))
    assert session.due(clock.now()) is True
    first = await session.client()
    assert session.due(clock.now()) is False
    clock.set(at(9, 5, 59))
    assert await session.client() is first
    assert len(login.calls) == 1
    clock.set(at(9, 6, 0))
    assert session.status()["logged_in"] is False
    second = await session.client()
    assert second is not first
    assert len(login.calls) == 2
    clock.set(at(9, 8, 45))
    assert session.due(clock.now()) is False
    assert await session.client() is second
    assert len(login.calls) == 2


async def test_due_after_token_from_before_0600():
    session, clock, _, _ = make(at(8, 23, 0))
    await session.client()
    assert session.due(at(9, 8, 45)) is True


async def test_daily_cap_120_attempts():
    login = FakeLogin(fail=RuntimeError("down"))
    session, clock, _, _ = make(at(8, 9, 0), login)
    for _ in range(DAILY_ATTEMPT_CAP + 10):
        assert await session.ensure_login(force=True) is False
    assert len(login.calls) == DAILY_ATTEMPT_CAP
    assert session.status()["attempts_today"] == DAILY_ATTEMPT_CAP
    clock.set(at(9, 9, 0))
    await session.ensure_login(force=True)
    assert len(login.calls) == DAILY_ATTEMPT_CAP + 1
    assert session.status()["attempts_today"] == 1


async def test_overnight_failures_leave_the_trading_day_its_attempts():
    login = FakeLogin(fail=RuntimeError("down"))
    session, clock, _, _ = make(at(8, 0, 0), login)
    t = at(8, 0, 0)
    while t < at(8, 8, 45):
        clock.set(t)
        with pytest.raises(NotLoggedIn):
            await session.client()
        t += dt.timedelta(minutes=1)
    assert len(login.calls) == OFF_WINDOW_CAP
    clock.set(at(8, 8, 45))
    with pytest.raises(NotLoggedIn):
        await session.client()
    assert len(login.calls) == OFF_WINDOW_CAP + 1
    clock.set(at(8, 12, 0))
    with pytest.raises(NotLoggedIn):
        await session.client()
    assert len(login.calls) == OFF_WINDOW_CAP + 2
    clock.set(at(8, 15, 30))                             # window closed, off-window budget spent
    with pytest.raises(NotLoggedIn):
        await session.client()
    assert len(login.calls) == OFF_WINDOW_CAP + 2


async def test_disabled_feed_never_attempts():
    on = [True]
    session, clock, _, login = make(at(8, 9, 0), enabled=lambda: on[0])
    on[0] = False
    with pytest.raises(NotLoggedIn):
        await session.client()
    assert await session.ensure_login(force=True) is False
    assert login.calls == []
    on[0] = True
    await session.client()
    on[0] = False
    with pytest.raises(NotLoggedIn):                     # a cached client is not handed out either
        await session.client()
    assert len(login.calls) == 1


def test_default_totp_on_secretstr():
    code = default_totp(SecretStr("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"))   # 160-bit: pyotp does not warn
    assert len(code) == 6 and code.isdigit()


async def test_concurrent_callers_share_one_attempt():
    login = FakeLogin(delay=0.05)
    session, _, _, _ = make(at(8, 9, 0), login)
    clients = await asyncio.gather(*(session.client() for _ in range(5)))
    assert len(login.calls) == 1
    assert all(c is clients[0] for c in clients)


async def test_login_failure_logs_type_only(caplog):
    login = FakeLogin(fail=RuntimeError("bad totp s3cr3t eyJx.y.z"))
    session, _, _, _ = make(at(8, 9, 0), login)
    with caplog.at_level(logging.DEBUG):
        assert await session.ensure_login() is False
    assert "RuntimeError" in caplog.text
    assert "s3cr3t" not in caplog.text and "eyJ" not in caplog.text
    assert session.status()["last_error"] == "RuntimeError"


async def test_on_rejected_drops_client():
    session, clock, _, login = make(at(8, 9, 0))
    await session.client()
    session.on_rejected()
    assert session.status()["logged_in"] is False
    clock.set(at(8, 9, 5))
    await session.client()
    assert len(login.calls) == 2


async def test_status_and_repr_hold_no_secret():
    session, _, _, _ = make(at(8, 9, 0))
    await session.client()
    for text in (repr(session), str(session.status()), str(vars(session) if hasattr(session, "__dict__") else "")):
        assert "s3cr3t" not in text and "eyJ" not in text and "JBSWY3DP" not in text
    assert set(session.status()) == {"logged_in", "logged_in_at", "last_error", "next_try_at",
                                     "attempts_today", "message"}


class _FakeSDK:
    calls = []
    fail_token: Exception | None = None
    fail_ctor: Exception | None = None

    def __init__(self, token):
        if _FakeSDK.fail_ctor:
            raise _FakeSDK.fail_ctor
        _FakeSDK.calls.append(("init", token))

    @staticmethod
    def get_access_token(api_key, totp=None, secret=None):
        if _FakeSDK.fail_token:
            raise _FakeSDK.fail_token
        _FakeSDK.calls.append(("token", api_key, totp))
        return "access-eyJa.b.c"


@pytest.fixture
def fake_sdk(monkeypatch):
    _FakeSDK.calls = []
    _FakeSDK.fail_token = None
    _FakeSDK.fail_ctor = None
    monkeypatch.setattr(groww_client, "GrowwAPI", _FakeSDK)
    return _FakeSDK


def test_prices_only_client_login_uses_totp_flow(fake_sdk):
    client = PricesOnlyClient.login(SecretStr(TOKEN), "123456")
    assert fake_sdk.calls == [("token", TOKEN, "123456"), ("init", "access-eyJa.b.c")]
    assert repr(client) == "PricesOnlyClient()"
    assert not hasattr(client, "__dict__")
    assert not hasattr(client, "api")


@pytest.mark.parametrize("where", ["token", "ctor"])
def test_prices_only_client_login_hides_sdk_errors(fake_sdk, where):
    err = Exception("401 Bearer eyJa.b.c s3cr3t")
    if where == "token":
        fake_sdk.fail_token = err
    else:
        fake_sdk.fail_ctor = err
    with pytest.raises(ProviderUnavailable) as e:
        PricesOnlyClient.login(SecretStr(TOKEN), "123456")
    assert str(e.value) == "Exception"
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_not_logged_in_is_provider_unavailable():
    assert issubclass(NotLoggedIn, ProviderUnavailable)


class BlockingLogin(FakeLogin):
    """Stands in for GrowwAPI() hanging on a GET with no timeout."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def __call__(self, token, code):
        self.calls.append((token.get_secret_value(), code))
        self.release.wait(10)
        raise RuntimeError("released")


async def test_stalled_login_times_out_and_frees_the_lock(caplog):
    login = BlockingLogin()
    session, clock, _, _ = make(at(8, 9, 0), login, login_timeout=0.1)
    try:
        with caplog.at_level(logging.WARNING):
            results = await asyncio.wait_for(
                asyncio.gather(session.client(), session.client(), return_exceptions=True), timeout=5)
        assert all(isinstance(r, NotLoggedIn) for r in results)
        assert len(login.calls) == 1                     # the waiting caller shares the timed-out attempt
        assert session.status()["last_error"] == "TimeoutError"
        assert "groww login failed: TimeoutError" in caplog.text
        clock.set(at(8, 9, 5))                           # the lock is free: the next retry runs
        with pytest.raises(NotLoggedIn):
            await asyncio.wait_for(session.client(), timeout=5)
        assert len(login.calls) == 2
    finally:
        login.release.set()


async def test_forced_callers_waiting_on_a_failed_attempt_do_not_retry():
    login = FakeLogin(fail=RuntimeError("down"), delay=0.05)
    session, _, _, _ = make(at(8, 9, 0), login)
    results = await asyncio.gather(*(session.ensure_login(force=True) for _ in range(5)))
    assert results == [False] * 5
    assert len(login.calls) == 1


async def test_mint_time_is_taken_after_login_returns():
    clock = ManualClock(at(9, 5, 59))

    def slow_login(token, code):
        clock.set(at(9, 6, 0, ))                          # login completes after the 06:00 boundary
        return object()

    session = GrowwSession(clock, SessionClock(load_holidays()), lambda: True,
                           read=FakeRead(), login=slow_login, totp=fake_totp)
    assert await session.ensure_login() is True
    assert session.status()["logged_in_at"] == at(9, 6, 0).isoformat()
    assert session.status()["logged_in"] is True


async def test_off_window_attempts_count_toward_daily_cap():
    login = FakeLogin(fail=RuntimeError("down"))
    session, clock, _, _ = make(at(8, 7, 0), login)
    for _ in range(OFF_WINDOW_CAP + 5):
        await session.ensure_login(force=True)
    assert len(login.calls) == OFF_WINDOW_CAP
    clock.set(at(8, 9, 0))
    for _ in range(DAILY_ATTEMPT_CAP + 5):
        await session.ensure_login(force=True)
    assert len(login.calls) == DAILY_ATTEMPT_CAP
    assert session.status()["attempts_today"] == DAILY_ATTEMPT_CAP


async def test_weekend_on_demand_hits_off_window_subcap():
    login = FakeLogin(fail=RuntimeError("down"))
    session, clock, _, _ = make(at(12, 9, 0), login)    # Saturday: the whole day is off-window
    t = at(12, 9, 0)
    while t < at(12, 15, 0):
        clock.set(t)
        with pytest.raises(NotLoggedIn):
            await session.client()
        t += dt.timedelta(minutes=1)
    assert len(login.calls) == OFF_WINDOW_CAP


async def test_read_and_totp_run_off_the_event_loop_thread():
    loop_thread = threading.current_thread()
    seen = []
    plain_read = FakeRead()

    def read(account):
        seen.append(("read", threading.current_thread()))
        return plain_read(account)

    def totp(secret):
        seen.append(("totp", threading.current_thread()))
        return fake_totp(secret)

    session, _, _, login = make(at(8, 9, 0), read=read, totp=totp)
    await session.client()
    assert [k for k, _ in seen] == ["read", "read", "totp"]
    assert all(t is not loop_thread for _, t in seen)
