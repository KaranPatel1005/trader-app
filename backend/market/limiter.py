"""One shared limit for every Groww data call: rolling 1 s and 60 s windows of acquire times."""
import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class RateLimiter:
    def __init__(self, per_second: int = 8, per_minute: int = 250,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._per_second = per_second
        self._per_minute = per_minute
        self._now = now
        self._sleep = sleep
        self._times: deque[float] = deque()  # acquire times within the last 60 s, oldest first
        self._lock = asyncio.Lock()  # FIFO: waiters get their turn in arrival order

    def _prune(self, t: float) -> None:
        while self._times and self._times[0] <= t - 60.0:
            self._times.popleft()

    def _wait_needed(self, t: float) -> float:
        wait = 0.0
        if len(self._times) >= self._per_minute:
            wait = self._times[-self._per_minute] + 60.0 - t
        recent = [x for x in self._times if x > t - 1.0]
        if len(recent) >= self._per_second:
            wait = max(wait, recent[-self._per_second] + 1.0 - t)
        return wait

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                t = self._now()
                self._prune(t)
                wait = self._wait_needed(t)
                if wait <= 0:
                    self._times.append(t)
                    return
                await self._sleep(wait)

    def used_last_minute(self) -> int:
        self._prune(self._now())
        return len(self._times)
