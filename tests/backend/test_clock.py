from datetime import timedelta

from backend.clock import ManualClock, OffsetClock, make_clock
from backend.settings import Settings
from tests.helpers import ist


def test_manual_clock_advances():
    c = ManualClock(ist("2026-12-08 10:00"))
    c.advance(90)
    assert c.now() == ist("2026-12-08 10:01") + timedelta(seconds=30)


def test_offset_clock_runs_from_start():
    c = OffsetClock(ist("2026-12-08 10:00"))
    assert timedelta(0) <= c.now() - ist("2026-12-08 10:00") < timedelta(seconds=2)
    assert c.now().utcoffset() == timedelta(hours=5, minutes=30)


def test_make_clock_uses_dev_start(monkeypatch):
    monkeypatch.setenv("DEV_CLOCK_START", "2026-12-08T10:00:00+05:30")
    assert isinstance(make_clock(Settings(_env_file=None)), OffsetClock)
