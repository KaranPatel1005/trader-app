"""DailyJobs: login schedule, day saver cadence, keep-awake window, tunnel address, plain-log rotation.
Every collaborator is a fake; nothing reaches Groww, Cloudflare, Supabase or caffeinate."""
import asyncio
import datetime as dt
import logging

from backend.clock import ManualClock
from backend.jobs import DailyJobs
from engine.calendar import SessionClock, load_holidays
from tests.helpers import ist

SESSIONS = SessionClock(load_holidays())


class FakeAwake:
    def __init__(self):
        self.calls: list[bool] = []

    def set(self, wanted: bool) -> None:
        self.calls.append(wanted)

    @property
    def last(self) -> bool:
        return self.calls[-1]


class FakeSaver:
    def __init__(self, fail: Exception | None = None):
        self.runs = 0
        self.pending_today = False
        self.fail = fail

    async def run_once(self) -> int:
        self.runs += 1
        if self.fail is not None:
            raise self.fail
        return 0


class FakeGroww:
    def __init__(self, due=True, fail: Exception | None = None):
        self._due = due
        self.logins = 0
        self.fail = fail

    def due(self, now) -> bool:
        return self._due

    async def ensure_login(self, force: bool = False) -> bool:
        self.logins += 1
        if self.fail is not None:
            raise self.fail
        return True


class Tunnel:
    def __init__(self, urls):
        self.urls = list(urls)
        self.reads = 0

    async def __call__(self):
        self.reads += 1
        return self.urls.pop(0) if self.urls else None


class Writer:
    def __init__(self, fail_times: int = 0):
        self.written: list[str] = []
        self.attempts = 0
        self.fail_times = fail_times

    async def __call__(self, url: str) -> None:
        self.attempts += 1
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("db down postgresql://user:pw@host")
        self.written.append(url)


def jobs(start: dt.datetime, **kw):
    clock = ManualClock(start)
    awake = kw.pop("awake", None) or FakeAwake()
    j = DailyJobs(clock, SESSIONS, groww=kw.pop("groww", None), saver=kw.pop("saver", None),
                  awake=awake, endpoint_writer=kw.pop("endpoint_writer", None),
                  tunnel_reader=kw.pop("tunnel_reader", None), plain_logs=kw.pop("plain_logs", []),
                  **kw)
    return j, clock, awake


async def test_jobs_awake_window_on_trading_days_only():
    j, clock, awake = jobs(ist("2026-12-08 08:24"))  # Tuesday
    for t, want in (("08:24", False), ("08:25", True), ("15:59", True), ("16:00", False)):
        clock.set(ist(f"2026-12-08 {t}"))
        await j.run_once()
        assert awake.last is want, t
    saver = FakeSaver()
    j, clock, awake = jobs(ist("2026-12-08 16:10"), saver=saver)
    saver.pending_today = True
    await j.run_once()
    assert awake.last is True
    clock.set(ist("2026-12-08 16:30"))
    await j.run_once()
    assert awake.last is False
    saver.pending_today = False
    clock.set(ist("2026-12-08 16:10"))
    await j.run_once()
    assert awake.last is False
    clock.set(ist("2026-12-12 10:00"))  # Saturday
    await j.run_once()
    assert awake.last is False
    clock.set(ist("2026-12-25 10:00"))  # holiday
    await j.run_once()
    assert awake.last is False


async def test_jobs_writes_endpoint_only_on_change_and_retries_failure(caplog):
    a, b = "https://abc.trycloudflare.com", "https://xyz.trycloudflare.com"
    tunnel = Tunnel([a, a, None, b, b, b])
    writer = Writer(fail_times=1)
    j, clock, _ = jobs(ist("2026-12-08 10:00"), tunnel_reader=tunnel, endpoint_writer=writer)
    await j.run_once()                     # a: write fails
    assert writer.attempts == 1 and writer.written == []
    assert "ConnectionError" in caplog.text and "pw@host" not in caplog.text
    clock.advance(5)
    await j.run_once()                     # not 30 s yet: no read
    assert tunnel.reads == 1
    clock.advance(25)
    await j.run_once()                     # a again: retried and written
    assert writer.written == [a]
    clock.advance(30)
    await j.run_once()                     # None: nothing written
    clock.advance(30)
    await j.run_once()                     # b: changed
    clock.advance(30)
    await j.run_once()                     # b again: unchanged
    assert writer.written == [a, b] and tunnel.reads == 5


async def test_jobs_login_when_due_and_isolates_failures(caplog):
    groww = FakeGroww(due=True, fail=RuntimeError("Bearer eyJa.b.c"))
    saver = FakeSaver(fail=OSError("db password=hunter2"))
    tunnel = Tunnel(["https://abc.trycloudflare.com"])
    writer = Writer()
    j, clock, awake = jobs(ist("2026-12-08 09:00"), groww=groww, saver=saver,
                           tunnel_reader=tunnel, endpoint_writer=writer)
    with caplog.at_level(logging.WARNING, logger="backend.jobs"):
        await j.run_once()
    assert groww.logins == 1 and saver.runs == 1
    assert awake.calls == [True] and writer.written == ["https://abc.trycloudflare.com"]
    assert "RuntimeError" in caplog.text and "OSError" in caplog.text
    assert "eyJa" not in caplog.text and "hunter2" not in caplog.text
    # Not due: no login. Feed switched off: no login even when due.
    j2, _, _ = jobs(ist("2026-12-08 09:00"), groww=(g2 := FakeGroww(due=False)))
    await j2.run_once()
    assert g2.logins == 0
    j3, _, _ = jobs(ist("2026-12-08 09:00"), groww=(g3 := FakeGroww(due=True)), feed_enabled=lambda: False)
    await j3.run_once()
    assert g3.logins == 0


async def test_jobs_runs_saver_at_most_once_a_minute():
    saver = FakeSaver()
    j, clock, _ = jobs(ist("2026-12-08 15:45"), saver=saver)
    for _ in range(12):  # 60 s of 5 s steps
        await j.run_once()
        clock.advance(5)
    assert saver.runs == 1
    await j.run_once()
    assert saver.runs == 2


async def test_jobs_rotates_plain_logs_once_per_day(tmp_path):
    log1, log2 = tmp_path / "launchd-backend.log", tmp_path / "tunnel.log"
    log1.write_text("first\n")
    log2.write_text("tunnel\n")
    j, clock, _ = jobs(ist("2026-12-09 00:04"), plain_logs=[log1, log2])
    await j.run_once()  # before 00:05: nothing
    assert log1.read_text() == "first\n"
    clock.set(ist("2026-12-09 00:05"))
    await j.run_once()
    dated = tmp_path / "launchd-backend.log.2026-12-08"
    assert dated.read_text() == "first\n" and log1.read_text() == ""
    assert (tmp_path / "tunnel.log.2026-12-08").read_text() == "tunnel\n"
    log1.write_text("second\n")
    clock.advance(60)
    await j.run_once()  # same date: not again
    assert log1.read_text() == "second\n"
    # A restart on the same date runs it again; rotate_plain appends, so the first copy is kept.
    j2, clock2, _ = jobs(ist("2026-12-09 09:00"), plain_logs=[log1, log2])
    await j2.run_once()
    assert dated.read_text() == "first\nsecond\n" and log1.read_text() == ""
    # The next date rotates into the next dated copy.
    log1.write_text("third\n")
    clock2.set(ist("2026-12-10 00:06"))
    await j2.run_once()
    assert (tmp_path / "launchd-backend.log.2026-12-09").read_text() == "third\n"


async def test_jobs_rotation_failure_is_isolated(tmp_path, caplog, monkeypatch):
    from backend import jobs as jobs_mod
    calls = []

    def rotate(path, keep, day):
        calls.append((path.name, keep, day))
        if path.name == "a.log":
            raise PermissionError("/secret/path")
        return True

    monkeypatch.setattr(jobs_mod, "rotate_plain", rotate)
    awake = FakeAwake()
    j, _, _ = jobs(ist("2026-12-09 10:00"), plain_logs=[tmp_path / "a.log", tmp_path / "b.log"], awake=awake)
    await j.run_once()
    assert calls == [("a.log", 7, dt.date(2026, 12, 8)), ("b.log", 7, dt.date(2026, 12, 8))]
    assert "PermissionError" in caplog.text and "/secret/path" not in caplog.text
    assert awake.calls == [True]


async def test_run_forever_steps_until_stopped():
    saver = FakeSaver()
    j, _, awake = jobs(ist("2026-12-08 10:00"), saver=saver)
    stop = asyncio.Event()
    task = asyncio.create_task(j.run_forever(stop, every=0.01))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 1)
    assert len(awake.calls) >= 2 and saver.runs == 1


async def test_jobs_no_scheduled_login_after_1530():
    groww = FakeGroww(due=True)
    j, clock, _ = jobs(ist("2026-12-08 15:29"), groww=groww)
    await j.run_once()
    assert groww.logins == 1
    for t in ("15:30", "15:31", "18:00"):
        clock.set(ist(f"2026-12-08 {t}"))
        await j.run_once()
    assert groww.logins == 1
