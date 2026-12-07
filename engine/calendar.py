"""NSE session clock: trading days, market hours, MIS cutoffs. All times are IST."""
import datetime as dt
import json
from pathlib import Path

from engine import nsecore

_DEFAULT_PATH = Path(__file__).parent / "data" / "nse_holidays.json"


def load_holidays(path: str | None = None) -> dict[str, str]:
    """Holidays from the JSON file (`{"holidays": {date: name}}`) merged over nsecore.HOLIDAYS_2026."""
    holidays = dict(nsecore.HOLIDAYS_2026)
    with open(path or _DEFAULT_PATH) as f:
        holidays.update(json.load(f).get("holidays", {}))
    return holidays


class SessionClock:
    def __init__(self, holidays: dict[str, str],
                 mis_entry_cutoff: dt.time = dt.time(15, 0),
                 squareoff: dt.time = dt.time(15, 10)):
        self.holidays = holidays
        self.mis_entry_cutoff = mis_entry_cutoff
        self.squareoff = squareoff
        self._years = {int(d[:4]) for d in holidays}

    @staticmethod
    def _check_aware(now: dt.datetime) -> dt.datetime:
        if now.tzinfo is None:
            raise ValueError("naive datetime not allowed; use an IST-aware datetime")
        return now.astimezone(nsecore.IST)

    def calendar_loaded(self, d: dt.date) -> bool:
        return d.year in self._years

    def is_trading_day(self, d: dt.date) -> bool:
        return (self.calendar_loaded(d) and d.weekday() < 5
                and d.isoformat() not in self.holidays)

    def is_open(self, now: dt.datetime) -> bool:
        now = self._check_aware(now)
        return self.is_trading_day(now.date()) and nsecore.OPEN <= now.time() < nsecore.CLOSE

    def mis_entries_allowed(self, now: dt.datetime) -> bool:
        now = self._check_aware(now)
        return self.is_open(now) and now.time() < self.mis_entry_cutoff

    def squareoff_at(self, d: dt.date) -> dt.datetime:
        return dt.datetime.combine(d, self.squareoff, tzinfo=nsecore.IST)

    def close_at(self, d: dt.date) -> dt.datetime:
        return dt.datetime.combine(d, nsecore.CLOSE, tzinfo=nsecore.IST)

    def next_open(self, now: dt.datetime) -> dt.datetime | None:
        now = self._check_aware(now)
        for i in range(31):
            d = now.date() + dt.timedelta(days=i)
            if not self.is_trading_day(d):
                continue
            opening = dt.datetime.combine(d, nsecore.OPEN, tzinfo=nsecore.IST)
            if opening > now:
                return opening
        return None
