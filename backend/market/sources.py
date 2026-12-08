"""Price sources for FeedLoop. Prices only: nothing here can place anything at a broker.

`prices(now, universe, hot, apply)` calls `apply(symbol, ltp)` for each price as soon as it has it. The caller
stamps every tick with its own clock; a source never passes on the feed's time.

- `PollAll` (the fake feed) polls the whole universe on every call in batches of 50, counting each batch.
- `GrowwPrices` applies the live feed's fresh prices first, then batch-LTP polls the universe symbols the live
  feed did not deliver and that are due: hot symbols (open orders and positions) every 3 s, the rest every 30 s
  (spec §7, Decision 4). Polls go in batches of 50, each applied as soon as it arrives. A failed batch does
  not stop the others; the first failure is raised at the end, after the live part and every successful
  batch were applied, so nothing is lost and the loop logs it. A failed batch counts as polled (just not
  applied), so it is retried at its normal interval, never every step: a persistent error must not burn the
  shared rate budget or drop the token by rapid repeats.
"""
import datetime as dt
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Protocol

from backend.market.provider import MarketDataProvider

BATCH = 50
HOT_EVERY = timedelta(seconds=3)
COLD_EVERY = timedelta(seconds=30)

Apply = Callable[[str, float], Awaitable[None]]


class PriceSource(Protocol):
    async def prices(self, now: dt.datetime, universe: list[str], hot: set[str], apply: Apply) -> None: ...

    async def maintain(self, now: dt.datetime, market_open: bool, enabled: bool) -> None: ...

    async def close(self) -> None: ...


class LiveSnapshot(Protocol):
    """What GrowwPrices needs of backend.market.groww_feed.LiveFeed."""

    async def snapshot(self) -> dict[str, tuple[float, dt.datetime]]: ...

    async def maintain(self, market_open: bool) -> None: ...

    async def stop(self) -> None: ...


class PollAll:
    def __init__(self, provider: MarketDataProvider, on_request: Callable[[], None]) -> None:
        self._provider = provider
        self._on_request = on_request

    async def prices(self, now: dt.datetime, universe: list[str], hot: set[str], apply: Apply) -> None:
        for i in range(0, len(universe), BATCH):
            self._on_request()
            got = await self._provider.get_ltp(universe[i:i + BATCH])
            for symbol, ltp in got.items():
                await apply(symbol, ltp)

    async def maintain(self, now: dt.datetime, market_open: bool, enabled: bool) -> None:
        return None

    async def close(self) -> None:
        return None


class GrowwPrices:
    def __init__(self, live: LiveSnapshot | None, provider: MarketDataProvider) -> None:
        self._live = live
        self._provider = provider  # GrowwProvider: the shared limiter inside get_ltp
        self._polled: dict[str, dt.datetime] = {}  # symbol -> last poll attempt (success or failure)
        self._stopped = False

    def __repr__(self) -> str:
        return f"GrowwPrices(live={self._live is not None})"

    def _due(self, symbol: str, now: dt.datetime, hot: set[str]) -> bool:
        last = self._polled.get(symbol)
        return last is None or now - last >= (HOT_EVERY if symbol in hot else COLD_EVERY)

    async def prices(self, now: dt.datetime, universe: list[str], hot: set[str], apply: Apply) -> None:
        wanted = set(universe)
        live = await self._live.snapshot() if self._live is not None else {}
        for symbol, (ltp, _at) in live.items():
            if symbol in wanted:
                await apply(symbol, ltp)
        due = [s for s in universe if s not in live and self._due(s, now, hot)]
        for symbol in list(self._polled):
            if symbol not in wanted:
                del self._polled[symbol]
        problem: Exception | None = None
        for i in range(0, len(due), BATCH):
            batch = due[i:i + BATCH]
            for symbol in batch:  # attempted: not due again before its interval, even if it fails
                self._polled[symbol] = now
            try:
                got = await self._provider.get_ltp(batch)
            except Exception as e:
                if problem is None:
                    problem = e
                continue
            for symbol, ltp in got.items():
                await apply(symbol, ltp)
        if problem is not None:
            raise problem

    async def maintain(self, now: dt.datetime, market_open: bool, enabled: bool) -> None:
        if enabled:
            self._stopped = False
            if self._live is not None:
                await self._live.maintain(market_open)
            return
        if not self._stopped:  # the kill switch (Decision 14): drop the live feed once
            self._stopped = True
            if self._live is not None:
                await self._live.stop()

    async def close(self) -> None:
        if self._live is not None:
            await self._live.stop()
