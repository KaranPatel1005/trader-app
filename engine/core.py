"""Network-free core shared by the engine and the practice exchange: the IST clock constants,
the 2026 NSE holiday list, the Bar candle and NSE tick rounding.

Standard library only (datetime, math). Nothing here imports a network module; engine/nsecore.py
re-exports every name, so its callers keep working.
"""
import datetime
import math

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

PRE_OPEN = datetime.time(9, 0)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
SESSION_BARS_5M = 75  # 9:15 to 15:30 in 5-minute bars

# NSE equity (CM) trading holidays 2026, from nseindia.com/api/holiday-master
# (read 2026-11-04). Weekend dates are listed by NSE too; they change nothing.
# `alerts.py holidays --refresh` fetches the live list into trader/state.
HOLIDAYS_2026 = {
    "2026-01-15": "Municipal Corporation Election - Maharashtra",
    "2026-01-26": "Republic Day",
    "2026-02-15": "Mahashivratri",
    "2026-03-03": "Holi",
    "2026-03-21": "Id-Ul-Fitr (Ramadan Eid)",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-08-15": "Independence Day",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-08": "Diwali Laxmi Pujan (Muhurat trading session only)",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
}


class Bar(object):
    __slots__ = ("t", "o", "h", "l", "c", "v")

    def __init__(self, t, o, h, l, c, v):
        self.t, self.o, self.h, self.l, self.c, self.v = t, o, h, l, c, v

    def __repr__(self):
        return "Bar(%s o=%.2f h=%.2f l=%.2f c=%.2f v=%s)" % (self.t.strftime("%m-%d %H:%M"),
                                                              self.o, self.h, self.l, self.c, self.v)


# ---------------------------------------------------------------- numbers

def _q(x, tick):
    return round(x / tick, 6)


def round_down_tick(x, tick=0.05):
    return round(math.floor(_q(x, tick)) * tick, 2)


def round_up_tick(x, tick=0.05):
    return round(math.ceil(_q(x, tick)) * tick, 2)


def round_half_tick(x, tick=0.05):
    return round(math.floor(_q(x, tick) + 0.5) * tick, 2)
