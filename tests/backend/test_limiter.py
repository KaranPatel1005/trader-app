"""RateLimiter: rolling 1 s and 60 s windows, with an injected monotonic clock and sleep."""
import asyncio

from backend.market.limiter import RateLimiter


class FakeTime:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


async def test_limiter_8_per_second_250_per_minute():
    ft = FakeTime()
    lim = RateLimiter(per_second=8, per_minute=250, now=ft.now, sleep=ft.sleep)
    for _ in range(8):
        await lim.acquire()
    assert ft.sleeps == []
    await lim.acquire()  # 9th inside the same second waits for the window to roll
    assert len(ft.sleeps) == 1 and abs(ft.sleeps[0] - 1.0) < 1e-9
    assert lim.used_last_minute() == 9

    # Spread the rest of the minute at 4/s: no per-second waits, then the 251st waits for the minute.
    ft2 = FakeTime()
    lim2 = RateLimiter(per_second=8, per_minute=250, now=ft2.now, sleep=ft2.sleep)
    for i in range(250):
        ft2.t = 1000.0 + i * 0.2
        await lim2.acquire()
    assert ft2.sleeps == [] and lim2.used_last_minute() == 250
    ft2.t = 1000.0 + 50.0
    await lim2.acquire()
    assert len(ft2.sleeps) == 1 and abs(ft2.sleeps[0] - 10.0) < 1e-9
    assert lim2.used_last_minute() == 250  # the first acquire has aged out


async def test_used_last_minute_ages_out():
    ft = FakeTime()
    lim = RateLimiter(now=ft.now, sleep=ft.sleep)
    await lim.acquire()
    await lim.acquire()
    ft.t += 60.0
    assert lim.used_last_minute() == 0


async def test_limiter_fifo_under_concurrency():
    ft = FakeTime()
    lim = RateLimiter(per_second=2, per_minute=250, now=ft.now, sleep=ft.sleep)
    order = []

    async def take(i):
        await lim.acquire()
        order.append(i)

    await asyncio.gather(*(take(i) for i in range(5)))
    assert order == [0, 1, 2, 3, 4]
    assert len(ft.sleeps) == 2
