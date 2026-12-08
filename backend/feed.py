"""FeedLoop: drives ExchangeService from the price provider and the clock.

Each step: while the service is catching up, only retry the catch-up (at most once a minute,
and, when it needs candles, not while the feed is switched off: the provider's request budget is
shared; a catch-up that needs no provider call completes even with the feed off). Otherwise poll
prices while the feed is on and the market open, run the timers, prune once a trading day after
the close, and save a changed snapshot every 30 s. Prices only: there is no order path here.

Prices come from a PriceSource (backend/market/sources.py): PollAll for the fake feed (the whole
universe every step, as before) or GrowwPrices (live feed plus batch-LTP fallback). The source's
`maintain` runs every step that is not catching up (it drops the live feed when the feed is
switched off; a live-feed start or rebuild runs in the background, so polling goes on meanwhile),
and every step ends with the service's "Prices delayed" check. While catching up,
`maintain` runs only when the feed is off or the market closed, so a switch-off always drops the live
feed but the feed is never started before the catch-up is done.
"""
import asyncio
import datetime as dt
import logging

from backend.clock import Clock
from backend.market.provider import MarketDataProvider
from backend.market.sources import PollAll, PriceSource
from backend.service import CATCH_UP_DELAY, ExchangeService

log = logging.getLogger(__name__)

RETRY_EVERY = dt.timedelta(seconds=60)
SAVE_EVERY = dt.timedelta(seconds=30)


class FeedLoop:
    def __init__(self, service: ExchangeService, provider: MarketDataProvider, clock: Clock,
                 tick_seconds: float, source: PriceSource | None = None):
        self._service = service
        self._provider = provider
        self._source = source if source is not None else PollAll(provider, service.note_request)
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._last_retry_at: dt.datetime | None = None
        self._last_save_at: dt.datetime | None = None
        self._pruned_day: dt.date | None = None

    async def run_once(self) -> None:
        service, now = self._service, self._clock.now()
        if service.catching_up:
            # The kill switch and the close still drop the live feed while catching up; the feed is
            # never (re)started until the catch-up is done.
            market_open, enabled = service.session.is_open(now), service.settings.feed_enabled
            problem: Exception | None = None
            if not enabled or not market_open:
                try:
                    await self._source.maintain(now, market_open, enabled)
                except Exception as e:
                    problem = e
            await self._retry(now)
            await service.check_delayed()
            if problem is not None:
                raise problem
            return
        problem: Exception | None = None
        market_open, enabled = service.session.is_open(now), service.settings.feed_enabled
        try:
            await self._source.maintain(now, market_open, enabled)
            if enabled and market_open:
                await self._tick(now)
        except Exception as e:  # the timers below still run; the loop logs it
            problem = e
        await service.check_delayed()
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

    async def _tick(self, now: dt.datetime) -> None:
        service = self._service

        async def apply(symbol: str, ltp: float) -> None:
            await service.on_tick(symbol, ltp, self._clock.now())

        await self._source.prices(now, list(service.settings.universe), service.hot_symbols(),
                                  apply)

    async def close(self) -> None:
        await self._source.close()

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
