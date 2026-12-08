"""FeedLoop: drives ExchangeService from the price provider and the clock.

Each step: while the service is catching up, only retry the catch-up (at most once a minute,
and, when it needs candles, not while the feed is switched off: the provider's request budget is
shared; a catch-up that needs no provider call completes even with the feed off). Otherwise poll
prices while the feed is on and the market open, run the timers, prune once a trading day after
the close, and save a changed snapshot every 30 s. Prices only: there is no order path here.
"""
import asyncio
import datetime as dt
import logging

from backend.clock import Clock
from backend.market.provider import MarketDataProvider
from backend.service import CATCH_UP_DELAY, ExchangeService

log = logging.getLogger(__name__)

BATCH = 50
RETRY_EVERY = dt.timedelta(seconds=60)
SAVE_EVERY = dt.timedelta(seconds=30)


class FeedLoop:
    def __init__(self, service: ExchangeService, provider: MarketDataProvider, clock: Clock,
                 tick_seconds: float):
        self._service = service
        self._provider = provider
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._last_retry_at: dt.datetime | None = None
        self._last_save_at: dt.datetime | None = None
        self._pruned_day: dt.date | None = None

    async def run_once(self) -> None:
        service, now = self._service, self._clock.now()
        if service.catching_up:
            await self._retry(now)
            return
        problem: Exception | None = None
        if service.settings.feed_enabled and service.session.is_open(now):
            try:
                await self._tick()
            except Exception as e:  # the timers below still run; the loop logs it
                problem = e
        await service.on_time()
        today = now.date()
        if (self._pruned_day != today and service.session.is_trading_day(today)
                and now >= service.session.close_at(today)):
            await service.prune(today)
            self._pruned_day = today
        if self._last_save_at is None or now - self._last_save_at >= SAVE_EVERY:
            await service.save_if_dirty()
            self._last_save_at = now
        if problem is not None:
            raise problem

    async def _retry(self, now: dt.datetime) -> None:
        service = self._service
        if not service.settings.feed_enabled and service.catch_up_needs_provider():
            return
        if self._last_retry_at is not None and now - self._last_retry_at < RETRY_EVERY:
            return
        if now >= service.live_from + CATCH_UP_DELAY:  # else the service declines: no request
            self._last_retry_at = now
        await service.retry_catch_up()

    async def _tick(self) -> None:
        service = self._service
        universe = list(service.settings.universe)
        for i in range(0, len(universe), BATCH):
            service.note_request()
            prices = await self._provider.get_ltp(universe[i:i + BATCH])
            for symbol, ltp in prices.items():
                await service.on_tick(symbol, ltp, self._clock.now())

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.run_once()
            except Exception as e:
                log.warning("feed loop step failed: %s", type(e).__name__)
            try:
                await asyncio.wait_for(stop.wait(), self._tick_seconds)
            except TimeoutError:
                pass
