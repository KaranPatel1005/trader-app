"""DaySaver: the 15:45 IST save of each traded (symbol, IST day)'s 1-minute candles to the
private stock-days bucket, with a stock_days row per file.

Fills are made through the service (place + tick). Fills on other days are the same real fill
with its filled_at moved by an UPDATE (the service cannot trade in the past or at night), and
the PER_RUN test copies one real fill under other symbols with an INSERT ... SELECT.

The RUN_EVERY gate: the 5-minute timer starts at a run that found pending pairs (and so called
the provider or storage). A run that is disabled, or that found nothing pending, does not start
it; see test_run_every_counts_only_runs_with_work.
"""
import datetime as dt
import gzip
import json
import logging

import pytest

from backend.daysaver import GIVE_UP_AFTER_DAYS, PER_RUN, DaySaver
from backend.db import store
from backend.db.database import ConnectionDatabase
from backend.market.provider import NotLoggedIn, ProviderUnavailable
from backend.storage import StorageError
from engine.calendar import SessionClock, load_holidays
from engine.core import Bar
from tests.db.helpers import limit_buy, make_user, one
from tests.helpers import ist

DAY = dt.date(2026, 12, 8)
FIVE_MIN = 300


def day_bars(day: dt.date, base: float = 100.0) -> list[Bar]:
    """375 one-minute bars, 09:15 to 15:29 IST."""
    start = ist(f"{day:%Y-%m-%d} 09:15")
    return [Bar(start + dt.timedelta(minutes=i), base + i, base + i + 1, base + i - 1,
                base + i + 0.5, 10 * i) for i in range(375)]


class Candles:
    """The saver's provider: bars by (symbol, day), errors by symbol, and every call recorded."""

    def __init__(self, errors: dict[str, Exception] | None = None, empty: bool = False):
        self.errors = dict(errors or {})
        self.empty = empty
        self.calls: list[tuple[str, dt.date, int]] = []

    async def get_intraday_candles(self, symbol, day, interval_minutes=1):
        self.calls.append((symbol, day, interval_minutes))
        if symbol in self.errors:
            raise self.errors[symbol]
        return [] if self.empty else day_bars(day, 100.0 + len(symbol))


class FakeStorage:
    def __init__(self, fail_ensure: int = 0, fail_upload: int = 0):
        self.fail_ensure = fail_ensure
        self.fail_upload = fail_upload
        self.ensured = 0
        self.ensure_calls = 0
        self.uploads: dict[str, bytes] = {}
        self.upload_calls = 0

    async def ensure_bucket(self):
        self.ensure_calls += 1
        if self.fail_ensure:
            self.fail_ensure -= 1
            raise StorageError(502, "Supabase storage call failed")
        self.ensured += 1

    async def upload(self, path, data):
        self.upload_calls += 1
        if self.fail_upload:
            self.fail_upload -= 1
            raise StorageError(502, "Supabase storage call failed")
        self.uploads[path] = data


def saver(conn, clock, candles=None, storage=None, enabled=lambda: True) -> DaySaver:
    return DaySaver(ConnectionDatabase(conn), candles or Candles(), storage or FakeStorage(),
                    clock, SessionClock(load_holidays()), enabled)


async def trader(conn, svc, clock, email: str) -> str:
    uid = await make_user(conn, email)
    await store.set_disclaimer(conn, uid, clock.now())
    await svc.open_wallet(uid, 100000)
    return uid


async def fill(svc, clock, user, cid, symbol, price) -> str:
    order, _ = await svc.place(user, limit_buy(cid, symbol, 1, price))
    clock.advance(1)
    await svc.on_tick(symbol, price - 1, clock.now())
    return order["id"]


async def move_fill(conn, order_id, at: dt.datetime) -> None:
    await conn.execute("update fills set filled_at = %s where order_id = %s", [at, order_id])


async def rows(conn):
    cur = await conn.execute(
        "select symbol, day, storage_path, bars from stock_days order by day, symbol")
    return await cur.fetchall()


async def test_saves_each_traded_symbol_day_once(svc, conn, clock, hub):
    a = await trader(conn, svc, clock, "a@x.test")
    b = await trader(conn, svc, clock, "b@x.test")
    await fill(svc, clock, a, "a1", "TCS", 3900.0)
    await fill(svc, clock, b, "b1", "TCS", 3900.0)
    await fill(svc, clock, a, "a2", "INFY", 1500.0)
    candles, storage = Candles(), FakeStorage()
    s = saver(conn, clock, candles, storage)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 2
    assert sorted(storage.uploads) == ["2026/12/08/INFY.json.gz", "2026/12/08/TCS.json.gz"]
    assert candles.calls == [("INFY", DAY, 1), ("TCS", DAY, 1)]
    payload = json.loads(gzip.decompress(storage.uploads["2026/12/08/TCS.json.gz"]))
    expected = day_bars(DAY, 103.0)
    assert payload["symbol"] == "TCS" and payload["day"] == "2026-12-08"
    assert payload["interval"] == 1 and len(payload["bars"]) == 375
    assert payload["bars"][0] == {"t": expected[0].t.isoformat(), "o": expected[0].o,
                                  "h": expected[0].h, "l": expected[0].l, "c": expected[0].c,
                                  "v": expected[0].v}
    assert [b["c"] for b in payload["bars"]] == [b.c for b in expected]
    assert await rows(conn) == [
        ("INFY", DAY, "stock-days/2026/12/08/INFY.json.gz", 375),
        ("TCS", DAY, "stock-days/2026/12/08/TCS.json.gz", 375)]
    assert await one(conn, "select saved_at from stock_days where symbol='TCS'") == clock.now()


async def test_not_before_1545_for_today(svc, conn, clock, hub, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    storage = FakeStorage()
    s = saver(conn, clock, storage=storage)
    clock.set(ist("2026-12-08 15:44"))
    assert s.pending_today is False
    assert await s.run_once() == 0 and storage.uploads == {}
    clock.set(ist("2026-12-08 15:45"))
    assert s.pending_today is True
    assert await s.run_once() == 1
    assert list(storage.uploads) == ["2026/12/08/TCS.json.gz"]
    assert s.pending_today is False


async def test_backfills_earlier_day_and_is_idempotent(svc, conn, clock, hub, learner):
    order_id = await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await move_fill(conn, order_id, ist("2026-12-04 10:00"))  # Friday
    candles, storage = Candles(), FakeStorage()
    s = saver(conn, clock, candles, storage)
    clock.set(ist("2026-12-08 09:00"))
    assert await s.run_once() == 1
    assert list(storage.uploads) == ["2026/12/04/TCS.json.gz"]
    assert await rows(conn) == [("TCS", dt.date(2026, 12, 4),
                                 "stock-days/2026/12/04/TCS.json.gz", 375)]
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 0
    assert storage.upload_calls == 1 and len(candles.calls) == 1


async def test_upload_failure_writes_no_row(svc, conn, clock, hub, learner, caplog):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    storage = FakeStorage(fail_upload=1)
    s = saver(conn, clock, storage=storage)
    clock.set(ist("2026-12-08 15:45"))
    caplog.set_level(logging.WARNING)
    assert await s.run_once() == 0
    assert await rows(conn) == [] and s.pending_today is True
    assert "StorageError" in caplog.text
    clock.advance(FIVE_MIN - 1)
    assert await s.run_once() == 0 and storage.upload_calls == 1  # RUN_EVERY not yet up
    clock.advance(1)
    assert await s.run_once() == 1
    assert [r[0] for r in await rows(conn)] == ["TCS"] and s.pending_today is False


async def test_empty_candles_not_saved(svc, conn, clock, hub, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    candles, storage = Candles(empty=True), FakeStorage()
    s = saver(conn, clock, candles, storage)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 0
    assert storage.uploads == {} and await rows(conn) == [] and s.pending_today is True
    candles.empty = False
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 1


async def test_bucket_ensured_lazily_after_startup_failure(svc, conn, clock, learner, caplog):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    candles = Candles(errors={"INFY": ProviderUnavailable("down")})
    storage = FakeStorage(fail_ensure=1)
    s = saver(conn, clock, candles, storage)
    clock.set(ist("2026-12-08 15:45"))
    caplog.set_level(logging.WARNING)
    assert await s.run_once() == 0
    assert storage.ensure_calls == 1 and storage.upload_calls == 0 and candles.calls == []
    assert "StorageError" in caplog.text
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 1  # TCS; INFY's candles fail this time
    assert storage.ensure_calls == 2 and storage.ensured == 1
    candles.errors.clear()
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 1  # INFY
    assert storage.ensure_calls == 2  # succeeded once: not asked again


async def test_no_bucket_call_when_nothing_pending(conn, clock):
    storage = FakeStorage()
    clock.set(ist("2026-12-08 15:45"))
    assert await saver(conn, clock, storage=storage).run_once() == 0
    assert storage.ensure_calls == 0


async def test_disabled_feed_saves_nothing(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    on = [False]
    candles, storage = Candles(), FakeStorage()
    s = saver(conn, clock, candles, storage, enabled=lambda: on[0])
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 0
    assert candles.calls == [] and storage.ensure_calls == 0 and storage.upload_calls == 0
    assert s.pending_today is False  # nothing will be saved while the feed is off
    on[0] = True
    assert await s.run_once() == 1  # the disabled run did not start the 5-minute timer


async def test_fill_date_is_ist(svc, conn, clock, hub, learner):
    order_id = await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await move_fill(conn, order_id, dt.datetime(2026, 12, 8, 23, 30, tzinfo=dt.UTC))
    assert await store.pending_stock_days(conn, DAY, dt.date(2026, 12, 9)) == [
        ("TCS", dt.date(2026, 12, 9))]
    assert await store.pending_stock_days(conn, DAY, DAY) == []
    storage = FakeStorage()
    s = saver(conn, clock, storage=storage)
    clock.set(ist("2026-12-09 15:45"))
    assert await s.run_once() == 1
    assert list(storage.uploads) == ["2026/12/09/TCS.json.gz"]


async def test_pending_stock_days_order_and_window(svc, conn, clock, learner):
    a = await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    await fill(svc, clock, learner, "c3", "HAL", 4000.0)
    await move_fill(conn, a, ist("2026-12-07 10:00"))
    assert await store.pending_stock_days(conn, dt.date(2026, 12, 1), DAY) == [
        ("TCS", dt.date(2026, 12, 7)), ("HAL", DAY), ("INFY", DAY)]
    assert await store.pending_stock_days(conn, DAY, DAY) == [("HAL", DAY), ("INFY", DAY)]
    await store.insert_stock_day(conn, "HAL", DAY, "stock-days/2026/12/08/HAL.json.gz", 375,
                                 clock.now())
    await store.insert_stock_day(conn, "HAL", DAY, "other", 1, clock.now())  # do nothing
    assert await rows(conn) == [("HAL", DAY, "stock-days/2026/12/08/HAL.json.gz", 375)]
    assert await store.pending_stock_days(conn, DAY, DAY) == [("INFY", DAY)]


async def test_at_most_per_run_files(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    for i in range(PER_RUN + 4):
        await conn.execute(
            "insert into fills select gen_random_uuid(), order_id, user_id, wallet_id, %s, side,"
            " product, qty, price, ltp_at_fill, charges, source, filled_at"
            " from fills where symbol = 'TCS'", [f"S{i:02d}"])
    storage = FakeStorage()
    s = saver(conn, clock, storage=storage)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == PER_RUN
    assert s.pending_today is True
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 5
    assert len(storage.uploads) == PER_RUN + 5 and s.pending_today is False


async def test_old_days_given_up_and_logged_once(svc, conn, clock, learner, caplog):
    edge = DAY - dt.timedelta(days=GIVE_UP_AFTER_DAYS)
    a = await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    b = await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    await move_fill(conn, a, ist(f"{edge:%Y-%m-%d} 10:00"))
    await move_fill(conn, b, ist(f"{edge - dt.timedelta(days=1):%Y-%m-%d} 10:00"))
    candles = Candles()
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 09:00"))
    caplog.set_level(logging.WARNING)
    assert await s.run_once() == 1
    assert candles.calls == [("TCS", edge, 1)]
    clock.advance(FIVE_MIN)
    await s.run_once()
    gave_up = [r.getMessage() for r in caplog.records if "given up" in r.getMessage()]
    assert gave_up == [f"day saver: INFY {edge - dt.timedelta(days=1)} given up"]


async def test_one_failing_pair_does_not_stop_others(svc, conn, clock, learner, caplog):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    await fill(svc, clock, learner, "c3", "HAL", 4000.0)
    candles = Candles(errors={"HAL": ProviderUnavailable("SECRETMSG"),
                              "INFY": RuntimeError("SECRETMSG")})
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:45"))
    caplog.set_level(logging.DEBUG)
    assert await s.run_once() == 1
    assert [c[0] for c in candles.calls] == ["HAL", "INFY", "TCS"]
    assert [r[0] for r in await rows(conn)] == ["TCS"]
    assert "ProviderUnavailable" in caplog.text and "RuntimeError" in caplog.text
    assert "SECRETMSG" not in caplog.text


async def test_not_logged_in_ends_the_run(svc, conn, clock, learner, caplog):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    candles, storage = Candles(errors={"INFY": NotLoggedIn("SECRETMSG")}), FakeStorage()
    s = saver(conn, clock, candles, storage)
    clock.set(ist("2026-12-08 15:45"))
    caplog.set_level(logging.DEBUG)
    assert await s.run_once() == 0
    assert [c[0] for c in candles.calls] == ["INFY"] and storage.uploads == {}
    assert "NotLoggedIn" in caplog.text and "SECRETMSG" not in caplog.text
    assert s.pending_today is True


async def test_run_every_counts_only_runs_with_work(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await fill(svc, clock, learner, "c2", "INFY", 1500.0)
    candles = Candles(errors={"INFY": ProviderUnavailable("down")})
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:44"))
    assert await s.run_once() == 0  # nothing pending yet: the timer does not start
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 1  # TCS; the timer starts here
    candles.errors.clear()
    clock.set(ist("2026-12-08 15:49"))
    assert await s.run_once() == 0 and len(candles.calls) == 2
    clock.set(ist("2026-12-08 15:50"))
    assert await s.run_once() == 1  # INFY


async def test_pending_today_before_any_run_assumes_pending(svc, conn, clock, learner):
    s = saver(conn, clock)
    clock.set(ist("2026-12-08 15:45"))
    assert s.pending_today is True  # not yet known: keep the Mac awake until a run says so


@pytest.mark.parametrize("at, expected", [
    ("2026-12-08 15:44", False), ("2026-12-08 15:45", True), ("2026-12-08 16:20", True),
    ("2026-12-09 15:45", False), ("2026-12-25 15:45", False)])
async def test_pending_today_only_from_1545_on_trading_days(svc, conn, clock, learner, at,
                                                            expected):
    """Candles come back empty, so today's TCS stays pending after the run."""
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    s = saver(conn, clock, Candles(empty=True))
    clock.set(ist(at))
    await s.run_once()
    assert s.pending_today is expected


async def copy_fill(conn, symbol: str, at: dt.datetime) -> None:
    """Another fill like the existing TCS one, under `symbol` at `at`."""
    await conn.execute(
        "insert into fills select gen_random_uuid(), order_id, user_id, wallet_id, %s, side,"
        " product, qty, price, ltp_at_fill, charges, source, %s"
        " from fills where symbol = 'TCS' limit 1", [symbol, at])


class EmptyFor(Candles):
    """Empty candles for the symbols in `empty_symbols`, real bars for the rest."""

    def __init__(self, empty_symbols):
        super().__init__()
        self.empty_symbols = set(empty_symbols)

    async def get_intraday_candles(self, symbol, day, interval_minutes=1):
        bars = await super().get_intraday_candles(symbol, day, interval_minutes)
        return [] if symbol in self.empty_symbols else bars


async def test_stuck_older_pairs_do_not_block_today(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    stuck = [f"OLD{i:02d}" for i in range(PER_RUN + 3)]
    for symbol in stuck:
        await copy_fill(conn, symbol, ist("2026-12-04 10:00"))
    candles = EmptyFor(stuck)
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 1
    assert candles.calls[0] == ("TCS", DAY, 1)
    assert [r[0] for r in await rows(conn)] == ["TCS"] and s.pending_today is False
    assert len(candles.calls) == PER_RUN  # today's pair plus PER_RUN - 1 stuck ones


async def test_failed_older_pair_waits_an_hour(svc, conn, clock, learner):
    order_id = await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await move_fill(conn, order_id, ist("2026-12-04 10:00"))
    candles = Candles(errors={"TCS": ProviderUnavailable("down")})
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 09:00"))
    assert await s.run_once() == 0 and len(candles.calls) == 1
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 0 and len(candles.calls) == 1  # skipped
    clock.set(ist("2026-12-08 09:59"))
    assert await s.run_once() == 0 and len(candles.calls) == 1
    candles.errors.clear()
    clock.set(ist("2026-12-08 10:00"))
    assert await s.run_once() == 1 and len(candles.calls) == 2


async def test_skipped_pairs_free_their_slots(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    stuck = [f"A{i:02d}" for i in range(PER_RUN)]
    later = [f"B{i:02d}" for i in range(3)]
    for symbol in stuck + later:
        await copy_fill(conn, symbol, ist("2026-12-04 10:00"))
    await conn.execute("delete from fills where symbol = 'TCS'")
    candles = EmptyFor(stuck)
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 09:00"))
    assert await s.run_once() == 0  # the first PER_RUN pairs are all empty
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 3
    assert [c[0] for c in candles.calls[PER_RUN:]] == later


async def test_today_pair_retries_every_run(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    candles = Candles(empty=True)
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 0
    clock.advance(FIVE_MIN)
    candles.empty = False
    assert await s.run_once() == 1 and len(candles.calls) == 2


async def test_today_done_when_only_backed_off_older_pairs_remain(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    await copy_fill(conn, "OLD", ist("2026-12-04 10:00"))
    candles = EmptyFor(["OLD"])
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:40"))
    assert await s.run_once() == 0  # OLD comes back empty: backed off for an hour
    await store.insert_stock_day(conn, "TCS", DAY, "stock-days/2026/12/08/TCS.json.gz", 375,
                                 clock.now())  # today's pair already saved (say, by an earlier process)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 0 and len(candles.calls) == 1  # OLD skipped
    assert s.pending_today is False


async def test_new_fill_for_today_after_done_run_is_pending_again(svc, conn, clock, learner):
    await fill(svc, clock, learner, "c1", "TCS", 3900.0)
    candles = EmptyFor(["LATE"])
    s = saver(conn, clock, candles)
    clock.set(ist("2026-12-08 15:45"))
    assert await s.run_once() == 1 and s.pending_today is False
    await copy_fill(conn, "LATE", ist("2026-12-08 10:00"))  # e.g. a catch_up fill for today
    clock.advance(FIVE_MIN)
    assert await s.run_once() == 0
    assert s.pending_today is True
