from datetime import date, timedelta

from backend.clock import ManualClock
from backend.exchange.rules import on_tick
from backend.market.fake import FakeProvider
from tests.helpers import ist


def make(at, seed=0):
    return FakeProvider(ManualClock(at), seed=seed)


async def test_deterministic_and_on_tick():
    a, b = make(ist("2026-12-08 10:00")), make(ist("2026-12-08 10:00"))
    pa, pb = await a.get_ltp(["TCS", "INFY"]), await b.get_ltp(["TCS", "INFY"])
    assert pa == pb and pa["TCS"] != pa["INFY"]
    assert all(p > 0 and on_tick(p) for p in pa.values())


async def test_seed_changes_path():
    a = await make(ist("2026-12-08 10:00"), seed=1).get_ltp(["TCS"])
    b = await make(ist("2026-12-08 10:00"), seed=2).get_ltp(["TCS"])
    assert a != b


async def test_candles_consistent_and_only_finished_minutes():
    p = make(ist("2026-12-08 10:00") + timedelta(seconds=30))
    bars = await p.get_intraday_candles("TCS", date(2026, 12, 8))
    assert len(bars) == 45 and bars[0].t == ist("2026-12-08 09:15") and bars[-1].t == ist("2026-12-08 09:59")
    assert all(b.l <= min(b.o, b.c) <= max(b.o, b.c) <= b.h for b in bars)
    assert all(b.v == 0 and on_tick(b.o) and on_tick(b.c) for b in bars)


async def test_candles_chain_and_full_past_day_and_interval():
    p = make(ist("2026-12-09 10:00"))
    bars = await p.get_intraday_candles("TCS", date(2026, 12, 8))
    assert len(bars) == 375 and bars[-1].t == ist("2026-12-08 15:29")
    five = await p.get_intraday_candles("TCS", date(2026, 12, 8), interval_minutes=5)
    assert len(five) == 75 and five[0].o == bars[0].o and five[0].c == bars[4].c
    assert five[0].h == max(b.h for b in bars[:5]) and five[0].l == min(b.l for b in bars[:5])


async def test_future_and_non_trading_day_have_no_candles():
    p = make(ist("2026-12-08 10:00"))
    assert await p.get_intraday_candles("TCS", date(2026, 12, 9)) == []
    assert await p.get_intraday_candles("TCS", date(2026, 12, 6)) == []  # Sunday


async def test_ltp_matches_candle_open():
    clock = ManualClock(ist("2026-12-08 10:00"))
    p = FakeProvider(clock)
    bars = await p.get_intraday_candles("TCS", date(2026, 12, 8))
    bar = next(b for b in bars if b.t == ist("2026-12-08 09:30"))
    clock.set(ist("2026-12-08 09:30"))
    assert (await p.get_ltp(["TCS"]))["TCS"] == bar.o


async def test_before_open_is_day_open_and_after_close_is_day_close():
    clock = ManualClock(ist("2026-12-08 16:00"))
    p = FakeProvider(clock)
    bars = await p.get_intraday_candles("TCS", date(2026, 12, 8))
    assert len(bars) == 375
    assert (await p.get_ltp(["TCS"]))["TCS"] == bars[-1].c
    clock.set(ist("2026-12-08 08:00"))
    assert (await p.get_ltp(["TCS"]))["TCS"] == bars[0].o


async def test_non_trading_day_is_last_trading_close():
    clock = ManualClock(ist("2026-12-11 16:00"))  # Friday
    p = FakeProvider(clock)
    friday = (await p.get_ltp(["TCS"]))["TCS"]
    clock.set(ist("2026-12-13 12:00"))  # Sunday
    assert (await p.get_ltp(["TCS"]))["TCS"] == friday


async def test_quote_fields():
    p = make(ist("2026-12-08 11:00") + timedelta(seconds=7))
    q = await p.get_quote("TCS")
    assert q.symbol == "TCS" and q.low <= q.ltp <= q.high and q.low <= q.open <= q.high
    assert q.at == ist("2026-12-08 11:00") + timedelta(seconds=7)
    prev = await make(ist("2026-12-07 16:00")).get_ltp(["TCS"])
    assert q.prev_close == prev["TCS"]


async def test_cache_keeps_at_most_two_days():
    clock = ManualClock(ist("2026-12-08 10:00"))
    p = FakeProvider(clock)
    for d in ("2026-12-04", "2026-12-07", "2026-12-08"):
        clock.set(ist(f"{d} 10:00"))
        await p.get_ltp(["TCS"])
    assert len({day for _, day in p._paths}) <= 2
