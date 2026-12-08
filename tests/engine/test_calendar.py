import datetime as dt, pytest
from engine.calendar import SessionClock, load_holidays
from engine.core import IST
def ist(s): return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
C = SessionClock(load_holidays())

def test_open_hours():
    assert not C.is_open(ist("2026-12-08 09:14"))
    assert C.is_open(ist("2026-12-08 09:15"))
    assert C.is_open(ist("2026-12-08 15:29"))
    assert not C.is_open(ist("2026-12-08 15:30"))

def test_weekend_and_holiday_closed():
    assert not C.is_open(ist("2026-12-12 10:00"))   # Saturday
    assert not C.is_open(ist("2026-12-25 10:00"))   # Christmas

def test_mis_cutoff():
    assert C.mis_entries_allowed(ist("2026-12-08 14:59"))
    assert not C.mis_entries_allowed(ist("2026-12-08 15:00"))

def test_unknown_year_is_not_trading():
    c = SessionClock({"2026-12-25": "Christmas"})  # fixed: independent of the shipped file
    assert c.calendar_loaded(dt.date(2026, 12, 8))
    assert not c.calendar_loaded(dt.date(2027, 1, 4))
    assert not c.is_open(ist("2027-01-04 10:00"))

def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        C.is_open(dt.datetime(2026, 12, 8, 10, 0))

def test_next_open_skips_christmas():
    assert C.next_open(ist("2026-12-24 16:00")) == ist("2026-12-28 09:15")
