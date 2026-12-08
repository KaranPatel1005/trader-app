import datetime as dt

from engine.core import IST


def ist(s: str) -> dt.datetime:
    """'2026-12-08 10:00' -> IST-aware datetime."""
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
