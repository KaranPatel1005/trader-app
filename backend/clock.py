"""Clocks: every one returns IST-aware datetimes."""
import datetime as dt
from typing import Protocol

from backend.settings import Settings
from engine.core import IST


class Clock(Protocol):
    def now(self) -> dt.datetime: ...


class SystemClock:
    def now(self) -> dt.datetime:
        return dt.datetime.now(IST)


class OffsetClock:
    """Runs in real time, but as if it were `start` at construction."""

    def __init__(self, start: dt.datetime) -> None:
        self._offset = start - dt.datetime.now(IST)

    def now(self) -> dt.datetime:
        return (dt.datetime.now(IST) + self._offset).astimezone(IST)


class ManualClock:
    """A clock tests move by hand."""

    def __init__(self, start: dt.datetime) -> None:
        self._now = start.astimezone(IST)

    def now(self) -> dt.datetime:
        return self._now

    def set(self, t: dt.datetime) -> None:
        self._now = t.astimezone(IST)

    def advance(self, seconds: float) -> None:
        self._now += dt.timedelta(seconds=seconds)


def make_clock(settings: Settings) -> Clock:
    if settings.dev_clock_start is not None:
        return OffsetClock(settings.dev_clock_start)
    return SystemClock()
