"""GrowwProvider over PricesOnlyClient, with a fake SDK object injected. Nothing reaches Groww."""
import asyncio
import copy
import datetime as dt
import logging
import pickle
import threading
from datetime import date

import pytest
from growwapi.groww import exceptions as sdk_exc

from backend.clock import ManualClock
from backend.market.groww import PROVIDER_LIMIT_PER_MINUTE, GrowwProvider
from backend.market.groww_client import (CANDLE_INTERVAL_MIN_1, EXCHANGE_NSE, SEGMENT_CASH, PricesOnlyClient,
                                         PricesOnlyFeed)
from backend.market.limiter import RateLimiter
from backend.market.provider import NotLoggedIn, ProviderUnavailable, TokenRejected
from engine.core import IST
from tests.helpers import ist

DAY = date(2026, 12, 8)


class FakeSDK:
    """Stands in for a logged-in GrowwAPI object. Records every call."""

    def __init__(self, ltp=None, quote=None, candles=None, fail: Exception | None = None,
                 block: threading.Event | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.threads: list[int] = []
        self._ltp = ltp
        self._quote = quote
        self._candles = candles
        self.fail = fail
        self._block = block

    def _rec(self, name, kw):
        self.calls.append((name, kw))
        self.threads.append(threading.get_ident())
        if self._block is not None:
            self._block.wait(5)
        if self.fail is not None:
            raise self.fail

    def get_ltp(self, **kw):
        self._rec("get_ltp", kw)
        if self._ltp is not None:
            return self._ltp(kw) if callable(self._ltp) else self._ltp
        return {s: 100.0 + i for i, s in enumerate(kw["exchange_trading_symbols"])}

    def get_quote(self, **kw):
        self._rec("get_quote", kw)
        return self._quote

    def get_historical_candles(self, **kw):
        self._rec("get_historical_candles", kw)
        return {"candles": self._candles or []}

    def get_instrument_by_exchange_and_trading_symbol(self, **kw):
        self._rec("get_instrument_by_exchange_and_trading_symbol", kw)
        return {"exchange_token": 2885, "trading_symbol": kw["trading_symbol"]}


class FakeSession:
    def __init__(self, sdk: FakeSDK | None = None, not_logged_in: bool = False):
        self._client = PricesOnlyClient(sdk) if sdk is not None else None
        self._not_logged_in = not_logged_in
        self.rejected = 0

    async def client(self):
        if self._not_logged_in:
            raise NotLoggedIn("Price feed not logged in")
        return self._client

    def on_rejected(self):
        self.rejected += 1


class FakeTime:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    async def sleep(self, s):
        self.t += s


def provider(sdk=None, not_logged_in=False, now=None, **kw):
    session = FakeSession(sdk, not_logged_in)
    ft = FakeTime()
    lim = RateLimiter(now=ft.now, sleep=ft.sleep)
    clock = ManualClock(now or ist("2026-12-08 10:00"))
    return GrowwProvider(session, lim, clock, **kw), session, lim


def test_constants_come_from_the_sdk():
    assert (EXCHANGE_NSE, SEGMENT_CASH, CANDLE_INTERVAL_MIN_1) == ("NSE", "CASH", "1minute")
    assert PROVIDER_LIMIT_PER_MINUTE == 250


async def test_get_ltp_batches_of_50_and_strips_prefix():
    sdk = FakeSDK()
    p, _, lim = provider(sdk)
    symbols = [f"S{i:03d}" for i in range(120)]
    out = await p.get_ltp(symbols)
    assert [n for n, _ in sdk.calls] == ["get_ltp"] * 3
    sizes = [len(kw["exchange_trading_symbols"]) for _, kw in sdk.calls]
    assert sizes == [50, 50, 20]
    first = sdk.calls[0][1]
    assert first["segment"] == "CASH" and isinstance(first["exchange_trading_symbols"], tuple)
    assert first["exchange_trading_symbols"][0] == "NSE_S000"
    assert set(out) == set(symbols)
    assert out["S000"] == 100.0 and out["S050"] == 100.0 and out["S119"] == 119.0
    assert lim.used_last_minute() == 3


async def test_get_ltp_empty_makes_no_call():
    sdk = FakeSDK()
    p, _, _ = provider(sdk)
    assert await p.get_ltp([]) == {}
    assert sdk.calls == []


async def test_ltp_single_symbol_shape():
    sdk = FakeSDK(ltp={"ltp": 149.5, "NSE_INFY": 10.0})
    p, _, _ = provider(sdk)
    assert await p.get_ltp(["TCS"]) == {"TCS": 149.5}


async def test_ltp_drops_unrequested_and_non_numbers():
    sdk = FakeSDK(ltp={"NSE_TCS": 10, "NSE_INFY": True, "NSE_X": 5.0, "NSE_SBIN": "12", "ltp": 3.0})
    p, _, _ = provider(sdk)
    assert await p.get_ltp(["TCS", "INFY", "SBIN"]) == {"TCS": 10.0}


def test_client_ltp_refuses_more_than_50():
    client = PricesOnlyClient(FakeSDK())
    with pytest.raises(ValueError):
        client.ltp([f"S{i}" for i in range(51)])


def test_client_exchange_token_and_candles_arguments():
    sdk = FakeSDK(candles=[["2026-12-08T09:15:00", 1, 2, 0.5, 1.5, 100, None]])
    client = PricesOnlyClient(sdk)
    assert client.exchange_token("TCS") == "2885"
    assert client.candles("TCS", DAY) == [["2026-12-08T09:15:00", 1, 2, 0.5, 1.5, 100, None]]
    assert sdk.calls[0] == ("get_instrument_by_exchange_and_trading_symbol",
                            {"exchange": "NSE", "trading_symbol": "TCS"})
    assert sdk.calls[1] == ("get_historical_candles", {
        "exchange": "NSE", "segment": "CASH", "groww_symbol": "NSE-TCS",
        "start_time": "2026-12-08 09:15:00", "end_time": "2026-12-08 15:30:00",
        "candle_interval": "1minute", "timeout": 10})


async def test_candles_parse_ist_and_filter_session():
    rows = [
        ["2026-12-08T09:14:00", 9, 9, 9, 9, 9, None],
        ["2026-12-08T09:15:00", 1, 2, 0.5, 1.5, 100, None],
        ["2026-12-08T09:15:00", 7, 7, 7, 7, 7, None],
        ["2026-12-08T15:30:00", 3, 3, 3, 3, 3, None],
    ]
    sdk = FakeSDK(candles=rows)
    p, _, _ = provider(sdk)
    bars = await p.get_intraday_candles("TCS", DAY)
    assert len(bars) == 1
    b = bars[0]
    assert b.t == ist("2026-12-08 09:15") and b.t.utcoffset() == dt.timedelta(hours=5, minutes=30)
    assert (b.o, b.h, b.l, b.c, b.v) == (1, 2, 0.5, 1.5, 100)


async def test_candles_sorted_null_dropped_other_day_dropped_epoch_ok():
    epoch_0916 = int(ist("2026-12-08 09:16").timestamp())
    rows = [
        ["2026-12-08T09:17:00", 4, 4, 4, 4, 40, None],
        [epoch_0916, 3, 3, 3, 3, 30, None],
        ["2026-12-08T09:18:00", None, None, None, None, 0, None],
        ["2026-12-07T10:00:00", 5, 5, 5, 5, 5, None],
        ["2026-12-08 15:29:00", 6, 6, 6, 6, 60, None],
    ]
    p, _, _ = provider(FakeSDK(candles=rows))
    bars = await p.get_intraday_candles("TCS", DAY)
    assert [b.t for b in bars] == [ist("2026-12-08 09:16"), ist("2026-12-08 09:17"), ist("2026-12-08 15:29")]
    assert [b.c for b in bars] == [3, 4, 6]


async def test_candles_interval_other_than_1_is_refused():
    sdk = FakeSDK()
    p, _, _ = provider(sdk)
    with pytest.raises(ValueError):
        await p.get_intraday_candles("TCS", DAY, interval_minutes=5)
    assert sdk.calls == []


async def test_quote_maps_ohlc_and_prev_close():
    ms = int(ist("2026-12-08 10:05").timestamp() * 1000)
    q = {"last_price": 101.5, "day_change": 1.5, "last_trade_time": ms,
         "ohlc": {"open": 100.5, "high": 102.0, "low": 99.5, "close": 99.0}}
    sdk = FakeSDK(quote=q)
    p, _, _ = provider(sdk)
    out = await p.get_quote("TCS")
    assert sdk.calls == [("get_quote", {"exchange": "NSE", "segment": "CASH", "trading_symbol": "TCS",
                                                "timeout": 10})]
    assert (out.symbol, out.ltp, out.open, out.high, out.low, out.prev_close) == ("TCS", 101.5, 100.5, 102.0, 99.5,
                                                                                 100.0)
    assert out.at == ist("2026-12-08 10:05") and out.at.tzinfo == IST

    q2 = {"last_price": 101.5, "ohlc": {"open": 100.5, "high": 102.0, "low": 99.5, "close": 99.0}}
    p2, _, _ = provider(FakeSDK(quote=q2), now=ist("2026-12-08 11:00"))
    out2 = await p2.get_quote("TCS")
    assert out2.prev_close == 99.0 and out2.at == ist("2026-12-08 11:00")


async def test_quote_malformed_is_provider_unavailable():
    p, _, _ = provider(FakeSDK(quote={"ohlc": {}}))
    with pytest.raises(ProviderUnavailable):
        await p.get_quote("TCS")


async def test_provider_error_hides_message(caplog):
    caplog.set_level(logging.DEBUG)
    p, session, _ = provider(FakeSDK(fail=Exception("401 Bearer eyJa.b.c")))
    with pytest.raises(ProviderUnavailable) as ei:
        await p.get_ltp(["TCS"])
    assert str(ei.value) == "Exception"
    assert ei.value.__cause__ is None and ei.value.__context__ is None
    assert "eyJ" not in caplog.text
    assert session.rejected == 0


@pytest.mark.parametrize("exc", ["GrowwAPIAuthenticationException", "GrowwAPIAuthorisationException"])
async def test_auth_exception_drops_session_client(exc):
    sdk = FakeSDK(fail=getattr(sdk_exc, exc)())
    with pytest.raises(TokenRejected):
        PricesOnlyClient(sdk).ltp(["TCS"])
    p, session, _ = provider(sdk)
    with pytest.raises(ProviderUnavailable) as ei:
        await p.get_quote("TCS")
    assert type(ei.value) is ProviderUnavailable and str(ei.value) == "TokenRejected"
    assert ei.value.__context__ is None and ei.value.__cause__ is None
    assert session.rejected == 1


async def test_not_logged_in_makes_no_sdk_call():
    p, _, lim = provider(None, not_logged_in=True)
    with pytest.raises(NotLoggedIn):
        await p.get_ltp(["TCS"])
    with pytest.raises(NotLoggedIn):
        await p.get_intraday_candles("TCS", DAY)
    assert lim.used_last_minute() == 0


class FakeGrowwFeed:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def subscribe_ltp(self, instruments):
        self.calls.append(("subscribe_ltp", instruments))
        if self.fail:
            raise self.fail
        return {}

    def get_ltp(self):
        self.calls.append(("get_ltp", None))
        return {"ltp": {"NSE": {"CASH": {"2885": {"tsInMillis": 1, "ltp": 1.0}}}}}

    def unsubscribe_ltp(self, instruments):
        self.calls.append(("unsubscribe_ltp", instruments))
        return {}


def test_feed_wrapper_forwards_and_translates():
    inner = FakeGrowwFeed()
    feed = PricesOnlyFeed(inner)
    inst = [{"exchange": "NSE", "segment": "CASH", "exchange_token": "2885"}]
    feed.subscribe_ltp(inst)
    assert feed.get_ltp()["ltp"]["NSE"]["CASH"]["2885"]["ltp"] == 1.0
    feed.unsubscribe_ltp(inst)
    assert [c[0] for c in inner.calls] == ["subscribe_ltp", "get_ltp", "unsubscribe_ltp"]
    assert repr(feed) == "PricesOnlyFeed()"

    bad = PricesOnlyFeed(FakeGrowwFeed(fail=RuntimeError("Bearer eyJx.y.z")))
    with pytest.raises(ProviderUnavailable) as ei:
        bad.subscribe_ltp(inst)
    assert str(ei.value) == "RuntimeError"
    auth = PricesOnlyFeed(FakeGrowwFeed(fail=sdk_exc.GrowwAPIAuthenticationException()))
    with pytest.raises(TokenRejected):
        auth.subscribe_ltp(inst)


def test_make_feed_wraps_and_translates(monkeypatch):
    from backend.market import groww_client
    built = []

    def fake_feed(api):
        built.append(api)
        return FakeGrowwFeed()

    sdk = FakeSDK()
    monkeypatch.setattr(groww_client, "GrowwFeed", fake_feed)
    feed = PricesOnlyClient(sdk).make_feed()
    assert isinstance(feed, PricesOnlyFeed) and built == [sdk]

    def broken(api):
        raise ConnectionError("wss://x?jwt=eyJa.b.c")

    monkeypatch.setattr(groww_client, "GrowwFeed", broken)
    with pytest.raises(ProviderUnavailable) as ei:
        PricesOnlyClient(sdk).make_feed()
    assert str(ei.value) == "ConnectionError"


# ---------------------------------------------------------------- fix round 1


def _no_chain(err: BaseException) -> None:
    assert err.__context__ is None and err.__cause__ is None


@pytest.mark.parametrize("method,args", [("ltp", (["TCS"],)), ("quote", ("TCS",)), ("candles", ("TCS", DAY)),
                                         ("exchange_token", ("TCS",))])
def test_client_errors_have_no_context(method, args):
    client = PricesOnlyClient(FakeSDK(fail=RuntimeError("Bearer eyJa.b.c")))
    with pytest.raises(ProviderUnavailable) as ei:
        getattr(client, method)(*args)
    assert str(ei.value) == "RuntimeError"
    _no_chain(ei.value)


def test_feed_errors_have_no_context():
    feed = PricesOnlyFeed(FakeGrowwFeed(fail=RuntimeError("Bearer eyJa.b.c")))
    with pytest.raises(ProviderUnavailable) as ei:
        feed.subscribe_ltp([])
    _no_chain(ei.value)


async def test_provider_error_chain_is_empty_through_thread():
    p, _, _ = provider(FakeSDK(fail=RuntimeError("Bearer eyJa.b.c")))
    for call in (lambda: p.get_ltp(["TCS"]), lambda: p.get_quote("TCS"), lambda: p.get_intraday_candles("TCS", DAY)):
        with pytest.raises(ProviderUnavailable) as ei:
            await call()
        assert str(ei.value) == "RuntimeError"
        _no_chain(ei.value)


def test_login_error_has_no_context_and_clears_secrets(monkeypatch):
    from pydantic import SecretStr

    from backend.market import groww_client

    class FakeGrowwAPI:
        @staticmethod
        def get_access_token(api_key, totp):
            raise RuntimeError(f"rejected {api_key} {totp}")

    monkeypatch.setattr(groww_client, "GrowwAPI", FakeGrowwAPI)
    with pytest.raises(ProviderUnavailable) as ei:
        PricesOnlyClient.login(SecretStr("tok-s3cr3t"), "123456")
    assert str(ei.value) == "RuntimeError"
    _no_chain(ei.value)
    tb = ei.value.__traceback__
    while tb is not None:
        for v in tb.tb_frame.f_locals.values():
            assert "s3cr3t" not in repr(v) and "123456" not in repr(v)
            if isinstance(v, SecretStr):
                raise AssertionError("SecretStr left in a traceback frame")
        tb = tb.tb_next


@pytest.mark.parametrize("wrapper", [lambda: PricesOnlyClient(FakeSDK()), lambda: PricesOnlyFeed(FakeGrowwFeed())])
def test_wrappers_cannot_be_pickled_or_copied(wrapper):
    w = wrapper()
    for attempt in (lambda: pickle.dumps(w), lambda: copy.copy(w), lambda: copy.deepcopy(w),
                    lambda: w.__getstate__(), lambda: w.__reduce__(), lambda: w.__reduce_ex__(2)):
        with pytest.raises(TypeError):
            attempt()


async def test_call_timeout_becomes_provider_unavailable():
    gate = threading.Event()
    sdk = FakeSDK(block=gate)
    p, _, _ = provider(sdk, call_timeout=0.05)
    try:
        with pytest.raises(ProviderUnavailable) as ei:
            await p.get_ltp(["TCS"])
        assert str(ei.value) == "TimeoutError"
        _no_chain(ei.value)
    finally:
        gate.set()


def test_sdk_data_calls_pass_a_timeout():
    sdk = FakeSDK(quote={}, candles=[])
    client = PricesOnlyClient(sdk)
    client.ltp(["TCS"])
    client.quote("TCS")
    client.candles("TCS", DAY)
    assert [kw["timeout"] for _, kw in sdk.calls] == [10, 10, 10]


async def test_sdk_call_runs_off_the_event_loop_thread():
    sdk = FakeSDK()
    p, _, _ = provider(sdk)
    await p.get_ltp(["TCS"])
    assert sdk.threads and threading.get_ident() not in sdk.threads


@pytest.mark.parametrize("code", ["GA005", "401", "403"])
async def test_token_error_codes_in_failure_envelope_are_token_rejected(code):
    sdk = FakeSDK(fail=sdk_exc.GrowwAPIException(msg="Bearer eyJa.b.c", code=code))
    with pytest.raises(TokenRejected):
        PricesOnlyClient(sdk).ltp(["TCS"])
    p, session, _ = provider(sdk)
    with pytest.raises(ProviderUnavailable) as ei:
        await p.get_ltp(["TCS"])
    assert str(ei.value) == "TokenRejected" and session.rejected == 1


async def test_three_plain_sdk_errors_in_a_row_drop_the_client_once():
    sdk = FakeSDK(fail=sdk_exc.GrowwAPIException(msg="x", code="GA000"))
    p, session, _ = provider(sdk)
    for i in range(2):
        with pytest.raises(ProviderUnavailable, match="^GrowwAPIException$"):
            await p.get_ltp(["TCS"])
    assert session.rejected == 0
    sdk.fail = None  # a success resets the count
    await p.get_ltp(["TCS"])
    sdk.fail = sdk_exc.GrowwAPIException(msg="x", code="GA000")
    for i in range(2):
        with pytest.raises(ProviderUnavailable):
            await p.get_ltp(["TCS"])
    assert session.rejected == 0
    with pytest.raises(ProviderUnavailable):
        await p.get_ltp(["TCS"])
    assert session.rejected == 1
    for i in range(2):
        with pytest.raises(ProviderUnavailable):
            await p.get_ltp(["TCS"])
    assert session.rejected == 1  # counted afresh after the drop


async def test_other_errors_do_not_count_toward_token_suspicion():
    sdk = FakeSDK(fail=RuntimeError("x"))
    p, session, _ = provider(sdk)
    for i in range(5):
        with pytest.raises(ProviderUnavailable):
            await p.get_ltp(["TCS"])
    assert session.rejected == 0


async def test_candles_convert_to_float_and_drop_bad_rows():
    rows = [
        ["2026-12-08T09:15:00", "1", 2, 0.5, 1.5, 100, None],
        ["2026-12-08T09:16:00", float("nan"), 2, 1, 1, 1, None],
        ["2026-12-08T09:17:00", 1, 2, True, 1, 1, None],
        ["2026-12-08T09:18:00", 1, 2],
        ["2026-12-08T09:19:00", 1, 2, 1, "x", 1, None],
        None,
        {"t": 1},
        ["2026-12-08T09:20:00", 3, 4, 2, 3.5, 7.0, None],
    ]
    p, _, _ = provider(FakeSDK(candles=rows))
    bars = await p.get_intraday_candles("TCS", DAY)
    assert [b.t for b in bars] == [ist("2026-12-08 09:15"), ist("2026-12-08 09:20")]
    assert all(isinstance(x, float) for b in bars for x in (b.o, b.h, b.l, b.c))
    assert bars[0].o == 1.0 and bars[1].v == 7


async def test_candles_unexpected_shape_is_provider_unavailable():
    p, _, _ = provider(FakeSDK(candles=5))
    with pytest.raises(ProviderUnavailable) as ei:
        await p.get_intraday_candles("TCS", DAY)
    assert str(ei.value) == "TypeError"
    _no_chain(ei.value)


async def test_candles_all_outside_session_logs_one_warning(caplog):
    caplog.set_level(logging.WARNING)
    rows = [["2026-12-08T03:45:00", 1, 1, 1, 1, 1, None], ["2026-12-08T03:46:00", 1, 1, 1, 1, 1, None]]
    p, _, _ = provider(FakeSDK(candles=rows))
    assert await p.get_intraday_candles("TCS", DAY) == []
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert msgs == ["candle times outside session; check the timestamp format"]
    caplog.clear()
    p2, _, _ = provider(FakeSDK(candles=[]))
    assert await p2.get_intraday_candles("TCS", DAY) == []
    assert not caplog.records


# ---------------------------------------------------------------- task 4 fix round 1: closing a feed


class FakeSocket:
    def __init__(self, fail=None):
        self.closed = 0
        self.fail = fail

    async def close(self):
        self.closed += 1
        if self.fail:
            raise self.fail


class FakeNats:
    """Like growwapi's NatsClient: an event loop running forever on a daemon thread, and a socket."""

    def __init__(self, fail=None):
        self._socket = FakeSocket(fail)
        self._loop = asyncio.new_event_loop()
        self.consume_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self.consume_thread.start()


class FakeRegistry:
    _nats_clients: dict = {}


def _closable(monkeypatch, fail=None):
    from backend.market import groww_client
    monkeypatch.setattr(groww_client, "GrowwFeed", FakeRegistry)
    FakeRegistry._nats_clients = {}
    inner = FakeGrowwFeed()
    inner._client_key = ("jwt", "seed")
    inner._nats_client = FakeNats(fail)
    FakeRegistry._nats_clients[inner._client_key] = inner._nats_client
    FakeRegistry._nats_clients[("other", "x")] = "keep"
    return inner


def test_feed_close_releases_registry_socket_and_thread(monkeypatch):
    inner = _closable(monkeypatch)
    feed = PricesOnlyFeed(inner)
    feed.close()
    nats = inner._nats_client
    assert not nats.consume_thread.is_alive()
    assert nats._loop.is_closed()  # selector and self-pipe released
    assert nats._socket.closed == 1
    assert FakeRegistry._nats_clients == {("other", "x"): "keep"}
    feed.close()  # idempotent
    assert nats._socket.closed == 1


def test_feed_close_translates_errors_without_context_and_still_stops(monkeypatch):
    inner = _closable(monkeypatch, fail=RuntimeError("Bearer eyJa.b.c"))
    feed = PricesOnlyFeed(inner)
    with pytest.raises(ProviderUnavailable) as ei:
        feed.close()
    assert str(ei.value) == "RuntimeError"
    _no_chain(ei.value)
    assert not inner._nats_client.consume_thread.is_alive()
    assert inner._nats_client._loop.is_closed()
    feed.close()  # a second call does nothing


def test_make_feed_deletes_sdk_creds_files_on_success_and_failure(monkeypatch, tmp_path):
    import types

    from backend.market import groww_client
    monkeypatch.setattr(groww_client, "_sdk_files", types.SimpleNamespace(__file__=str(tmp_path / "files.py")))
    other = tmp_path / "keep.txt"
    other.write_text("x")

    def writing_feed(fail=None):
        def build(api):
            (tmp_path / "a.creds").write_text("jwt-s3cr3t")
            (tmp_path / "b.creds").write_text("seed-s3cr3t")
            if fail:
                raise fail
            return FakeGrowwFeed()
        return build

    monkeypatch.setattr(groww_client, "GrowwFeed", writing_feed())
    assert isinstance(PricesOnlyClient(FakeSDK()).make_feed(), PricesOnlyFeed)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt"]

    monkeypatch.setattr(groww_client, "GrowwFeed", writing_feed(ConnectionError("wss://x?jwt=eyJa.b.c")))
    with pytest.raises(ProviderUnavailable) as ei:
        PricesOnlyClient(FakeSDK()).make_feed()
    assert str(ei.value) == "ConnectionError"
    _no_chain(ei.value)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt"]

    # Nothing to delete (the SDK failed before writing) is fine too.
    monkeypatch.setattr(groww_client, "GrowwFeed", lambda api: FakeGrowwFeed())
    PricesOnlyClient(FakeSDK()).make_feed()


def test_sdk_creds_dir_is_the_installed_sdk_files_module():
    from backend.market import groww_client
    assert groww_client._sdk_files.__name__ == "growwapi.common.files"
    assert groww_client.SDK_CREDS_FILES == ("a.creds", "b.creds")
