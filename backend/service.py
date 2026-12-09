"""ExchangeService: hosts the practice exchange engine (backend/exchange/README.md, binding).

One asyncio.Lock covers each whole change: the engine call, building the rows, events and
snapshot, and one database transaction (`before` writes, store.save, `after` writes). A failed
save rebuilds the engine from the last saved snapshot and raises SaveFailed. Only publishing to
the hub happens after the lock is released.

Two clocks: `clock` (backend.clock) says what time it is now; `session` (engine.calendar) knows
the trading days, the market hours and the intraday times.
"""
import asyncio
import dataclasses
import datetime as dt
import gzip
import json
import logging
import math
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence

from psycopg import AsyncConnection

from backend.clock import Clock
from backend.db import store
from backend.db.database import Database
from backend.db.rows import RowSet, rows_from_changes
from backend.events import Hub, events_from_changes
from backend.exchange import (
    Changes, Exchange, OrderRequest, PriceTick, Status, state_from_dict, state_to_dict,
)
from backend.exchange.exchange import SQUAREOFF_PREFIX
from backend.market.provider import MarketDataProvider
from backend.settings_store import DEFAULTS, AppSettings, load_settings
from backend.storage import BUCKET
from engine.calendar import SessionClock, load_holidays
from engine.core import IST, OPEN, round_half_tick
from engine.nsecore import inr

log = logging.getLogger(__name__)

CATCHING_UP = "Practice exchange is catching up"
# Settings the engine never reads: changing them is allowed while catching up (so the admin
# can switch the feed off during an outage) and writes no snapshot then.
NON_ENGINE_KEYS = frozenset({"wallet_limits", "feed_enabled", "invite_days"})
CATCH_UP_DELAY = dt.timedelta(seconds=5)  # the minute before live_from must be finished
CANDLE_REFRESH = dt.timedelta(seconds=60)
MINUTE = dt.timedelta(minutes=1)
MAX_RATIO = 1000
DELAYED_AFTER = dt.timedelta(seconds=60)  # "Prices delayed" after this long without an applied price

Write = Callable[[AsyncConnection], Awaitable[None]]


class Refused(Exception):
    """An answer for the caller: the API maps it to `status` with `detail`."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class SaveFailed(Refused):
    def __init__(self) -> None:
        super().__init__(503, "Could not save, try again")


def _new_id(prefix: str) -> str:
    return str(uuid.uuid4())


def _has_rows(changes: Changes) -> bool:
    """True when the Changes hold anything to store (notes alone are not saved)."""
    return any((changes.orders, changes.fills, changes.wallets, changes.positions,
                changes.holdings, changes.trades))


def _valid_text_id(x) -> bool:
    return isinstance(x, str) and bool(x) and "|" not in x


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _iso(t: dt.datetime | None) -> str | None:
    return None if t is None else t.isoformat()


class ExchangeService:
    def __init__(self, db: Database, clock: Clock, provider: MarketDataProvider, hub: Hub,
                 holidays: dict[str, str] | None = None, provider_name: str = "fake",
                 request_limit: int | None = None,
                 login_status: Callable[[], dict] | None = None,
                 request_counter: Callable[[], int] | None = None,
                 live_status: Callable[[], dict] | None = None, storage=None):
        self._db = db
        self._storage = storage
        self._clock = clock
        self._provider = provider
        self._hub = hub
        self._holidays = holidays
        self._provider_name = provider_name
        self._request_limit = request_limit
        self._login_status = login_status
        self._request_counter = request_counter
        self._live_status = live_status
        self._delayed = False  # the last "Prices delayed" state published
        self._lock = asyncio.Lock()
        self._settings: AppSettings | None = None
        self._session: SessionClock | None = None
        self._ex: Exchange | None = None
        self._last_saved: dict | None = None
        self._gap_start: dt.datetime | None = None
        self._live_from: dt.datetime | None = None
        self._catching_up = False
        self._outage_written = False
        self._dirty = False
        self._last_tick_at: dt.datetime | None = None
        self._tick_times: deque[dt.datetime] = deque()
        self._request_times: deque[dt.datetime] = deque()
        self._candle_cache: dict[tuple[str, dt.date], tuple[dt.datetime, list[dict]]] = {}

    # ---- read-only properties -----------------------------------------------------------

    @property
    def settings(self) -> AppSettings:
        return self._settings

    @property
    def exchange(self) -> Exchange:
        return self._ex

    @property
    def session(self) -> SessionClock:
        return self._session

    @property
    def clock(self) -> Clock:
        return self._clock

    @property
    def catching_up(self) -> bool:
        return self._catching_up

    @property
    def live_from(self) -> dt.datetime | None:
        return self._live_from

    @property
    def provider_name(self) -> str:
        return self._provider_name

    # ---- the one write path -------------------------------------------------------------

    def _build(self, state) -> Exchange:
        return Exchange(self._settings.exchange_config(), self._session, _new_id, state)

    def _reload(self) -> None:
        """Discard the engine and rebuild it from the last saved snapshot."""
        self._ex = self._build(state_from_dict(self._last_saved))
        self._dirty = False

    def _guard(self) -> None:
        if self._catching_up:
            raise Refused(503, CATCHING_UP)

    def _engine(self, call: Callable[[], object], status: int = 500,
                detail: str = "Internal error"):
        """Run one engine call. A ValueError (a caller bug the engine caught) reloads the
        engine from the last save, is logged in one line, and is answered as Refused."""
        try:
            return call()
        except ValueError as e:
            log.error("engine call failed, reloaded the last save: %s", e)
            self._reload()
            raise Refused(status, detail) from None

    async def _save(self, changes: Changes, before: Sequence[Write] = (),
                    after: Sequence[Write] = (), snapshot: bool = True) -> dict[str, list[dict]]:
        """Store the call's rows and the snapshot in one transaction, with the `before` and
        `after` writes; return the events to publish once the lock is released. With
        snapshot=False only the `before` and `after` writes run. Hold the lock."""
        state = self._ex.state
        rows = rows_from_changes(changes, state) if _has_rows(changes) else RowSet()
        events = events_from_changes(changes, state)
        snap = state_to_dict(state)
        now = self._clock.now()
        try:
            async with self._db.transaction() as conn:
                for write in before:
                    await write(conn)
                if snapshot:
                    await store.save(conn, rows, snap, now)
                for write in after:
                    await write(conn)
        except asyncio.CancelledError:
            # A cancelled save (shutdown) must not leave the engine ahead of the database.
            log.warning("save cancelled, reloaded the last save")
            self._reload()
            raise
        except Exception as e:
            log.warning("save failed, reloaded the last save: %s", type(e).__name__)
            self._reload()
            raise SaveFailed() from None
        if snapshot:
            self._last_saved = snap
            self._dirty = False
        return events

    async def _save_or_mark(self, changes: Changes, changed: bool) -> dict[str, list[dict]]:
        """Save a call with rows now; otherwise mark the snapshot dirty only if the engine state
        `changed`, so idle timers (nights, the feed off) never rewrite the snapshot."""
        if _has_rows(changes):
            return await self._save(changes)
        if changed:
            self._dirty = True
        return {}

    def _day_marks(self) -> tuple:
        """The parts of the state a call can change without producing rows."""
        st = self._ex.state
        return st.latest_day, len(st.squared_off_days), len(st.closed_days)

    async def _publish(self, events: dict[str, list[dict]]) -> None:
        if events:
            await self._hub.publish_user_events(events)

    def _order_row(self, order) -> dict:
        return rows_from_changes(Changes(orders=[order]), self._ex.state).orders[0]

    def _wallet_row(self, wallet) -> dict:
        return rows_from_changes(Changes(wallets=[wallet]), self._ex.state).wallets[0]

    def _wallet_of(self, user_id: str):
        return next((w for w in self._ex.state.wallets.values() if w.user_id == user_id), None)

    # ---- startup and catch-up -----------------------------------------------------------

    async def start(self) -> None:
        async with self._db.connection() as conn:
            self._settings = await load_settings(conn)
            saved = await store.load_snapshot(conn)
        self._session = self._settings.session_clock(self._holidays or load_holidays())
        now = self._clock.now()
        if saved is None:
            self._ex = self._build(None)
            self._last_saved = state_to_dict(self._ex.state)
            self._live_from, self._catching_up = now, False
            async with self._lock:
                await self._save(Changes())
            return
        snap, saved_at = saved
        state = state_from_dict(snap)
        if now < saved_at or (state.latest_day is not None
                              and now.date().isoformat() < state.latest_day):
            raise RuntimeError(
                f"The clock is before the saved exchange state (saved at {saved_at.isoformat()},"
                f" latest day {state.latest_day}); fix the clock or DEV_CLOCK_START")
        self._ex = self._build(state)
        self._last_saved = snap
        self._gap_start = saved_at.astimezone(IST)  # the DB session's zone may differ
        self._live_from = now.replace(second=0, microsecond=0) + MINUTE
        self._catching_up = True
        await self.retry_catch_up()

    def hot_symbols(self) -> set[str]:
        """Symbols with an open order or a position: polled every 3 s when not live."""
        st = self._ex.state
        symbols = {o.symbol for o in st.orders.values() if o.status == Status.OPEN and o.symbol}
        symbols |= {symbol for _, symbol in st.positions}
        return symbols

    def _catch_up_symbols(self) -> list[str]:
        return sorted(self.hot_symbols())

    def _days(self, start: dt.date, end: dt.date) -> list[dt.date]:
        days, d = [], start
        while d <= end:
            if self._session.is_trading_day(d):
                days.append(d)
            d += dt.timedelta(days=1)
        return days

    def _overlaps_session(self, start: dt.datetime, end: dt.datetime) -> bool:
        return any(start < self._session.close_at(d)
                   and dt.datetime.combine(d, OPEN, tzinfo=IST) < end
                   for d in self._days(start.date(), end.date()))

    async def retry_catch_up(self) -> bool:
        """Replay the offline gap from minute candles; True once caught up. Does nothing (False)
        until 5 s after live_from, so the last minute of the gap is a finished candle.

        Each attempt first moves live_from forward to the latest minute boundary at least 5 s
        old: ticks were refused while catching up, so the candles must cover that time too
        (after a long provider failure, the whole outage). Ticks before live_from stay ignored.
        An attempt whose gap end a concurrent retry has since moved returns False without
        applying anything, so no minute is ever skipped.
        """
        if not self._catching_up:
            return True
        now = self._clock.now()
        if now < self._live_from + CATCH_UP_DELAY:
            return False
        self._live_from = self._gap_end_at(now)
        gap_start, gap_end = self._gap_start, self._live_from
        symbols = self._catch_up_symbols()  # nothing changes the engine while catching up
        bars: dict[str, list] = {}
        try:
            for symbol in symbols:
                bars[symbol] = []
                for day in self._days(gap_start.date(), gap_end.date()):
                    self.note_request()
                    bars[symbol] += await self._provider.get_intraday_candles(symbol, day)
        except Exception as e:
            log.warning("catch-up candles failed: %s", type(e).__name__)
            await self._record_failed_catch_up(symbols, type(e).__name__)
            return False
        async with self._lock:
            if not self._catching_up:
                return True
            if gap_end != self._live_from:
                return False  # a later retry moved live_from: its candles cover more minutes
            changes = self._engine(lambda: self._ex.catch_up_many(bars, gap_start, gap_end))
            after: list[Write] = []
            if self._overlaps_session(gap_start, gap_end):
                caught_up_at = self._clock.now()

                async def outage(conn: AsyncConnection) -> None:
                    await store.record_outage(conn, gap_start, gap_end, symbols, caught_up_at,
                                              None)

                after.append(outage)
            events = await self._save(changes, after=after)
            self._catching_up = False
        await self._publish(events)
        return True

    def _gap_end_at(self, now: dt.datetime) -> dt.datetime:
        """live_from moved to the latest minute boundary at least CATCH_UP_DELAY old."""
        latest = (now - CATCH_UP_DELAY).replace(second=0, microsecond=0)
        return max(latest, self._live_from)

    def catch_up_needs_provider(self) -> bool:
        """True when a catch-up attempt now would call the provider: some symbol has an open
        order or a position, and the gap holds a trading day. False when not catching up."""
        if not self._catching_up:
            return False
        end = self._gap_end_at(self._clock.now())
        return bool(self._catch_up_symbols()) and bool(
            self._days(self._gap_start.date(), end.date()))

    async def _record_failed_catch_up(self, symbols: list[str], problem: str) -> None:
        """One outages row for the first failure only."""
        async with self._lock:
            if self._outage_written:
                return
            try:
                async with self._db.transaction() as conn:
                    await store.record_outage(conn, self._gap_start, self._live_from, symbols,
                                              None, problem)
                self._outage_written = True
            except Exception as e:
                log.warning("could not record the outage: %s", type(e).__name__)

    # ---- wallets ------------------------------------------------------------------------

    def _check_amount(self, amount) -> None:
        limits = self._settings.wallet_limits
        if not _is_number(amount) or not limits.min <= amount <= limits.max:
            raise Refused(422, f"Amount must be between {inr(limits.min, 0)}"
                               f" and {inr(limits.max, 0)}")

    async def open_wallet(self, user_id: str, amount) -> dict:
        async with self._lock:
            self._guard()
            async with self._db.connection() as conn:
                profile = await store.get_profile(conn, user_id)
                if profile is None or profile.disclaimer_accepted_at is None:
                    raise Refused(409, "Accept the disclaimer first")
                if (await store.active_wallet(conn, user_id) is not None
                        or self._wallet_of(user_id) is not None):
                    raise Refused(409, "You already have a practice wallet")
            self._check_amount(amount)
            changes = self._engine(
                lambda: self._ex.open_wallet(user_id, amount, self._clock.now()))
            row = self._wallet_row(changes.wallets[0])
            events = await self._save(changes)
        await self._publish(events)
        return row

    async def reset_wallet(self, user_id: str, amount, actor: str | None = None) -> dict:
        async with self._lock:
            self._guard()
            self._check_amount(amount)
            old = self._wallet_of(user_id)
            if old is None:
                raise Refused(409, "Choose a practice amount first")
            old_id, now = old.id, self._clock.now()
            refusal = self._engine(lambda: self._ex.retire_wallet(old_id))
            if refusal is not None:
                raise Refused(409, refusal)
            changes = self._engine(lambda: self._ex.open_wallet(user_id, amount, now))
            new = self._wallet_row(changes.wallets[0])

            async def archive(conn: AsyncConnection) -> None:
                await store.archive_wallet(conn, old_id, now)

            after: list[Write] = []
            if actor is not None:
                async def audit(conn: AsyncConnection) -> None:
                    await store.audit(conn, actor, "wallet.reset", user_id,
                                      {"old_wallet_id": old_id, "new_wallet_id": new["id"],
                                       "amount": new["start_amount"]})

                after.append(audit)
            events = await self._save(changes, before=[archive], after=after)
        await self._publish(events)
        return new

    # ---- orders -------------------------------------------------------------------------

    async def place(self, user_id: str, req: dict) -> tuple[dict, bool]:
        cid = req.get("client_order_id")
        if not _valid_text_id(cid) or cid.startswith(SQUAREOFF_PREFIX):
            raise Refused(422, "Invalid order id")
        if not _valid_text_id(req.get("symbol")):
            raise Refused(422, "Unknown symbol")
        async with self._lock:
            self._guard()
            async with self._db.connection() as conn:
                existing = await store.find_order(conn, user_id, cid)
            if existing is not None:
                return existing, False
            wallet = self._wallet_of(user_id)
            if wallet is None:
                raise Refused(409, "Choose a practice amount first")
            order_req = OrderRequest(
                user_id, wallet.id, cid, req["symbol"], req.get("side"), req.get("product"),
                req.get("type"), req.get("qty"), req.get("limit_price"),
                req.get("trigger_price"))
            changes = self._engine(lambda: self._ex.place(order_req, self._clock.now()))
            row = self._order_row(changes.result)
            created = "duplicate" not in changes.notes
            events = await self._save(changes)
        await self._publish(events)
        return row, created

    async def preview(self, user_id: str, req: dict) -> dict:
        """What `place` would answer right now for `req`, without changing anything: the refusal
        reason or None, the charges of this leg and the cash it needs. Same checks and lock as
        place; nothing is stored or published."""
        symbol = req.get("symbol")
        if not _valid_text_id(symbol):
            raise Refused(422, "Unknown symbol")
        async with self._lock:
            self._guard()
            if symbol not in self._settings.universe:
                raise Refused(404, "Unknown symbol")
            wallet = self._wallet_of(user_id)
            if wallet is None:
                raise Refused(409, "Choose a practice amount first")
            order_req = OrderRequest(
                user_id, wallet.id, "preview", symbol, req.get("side"), req.get("product"),
                req.get("type"), req.get("qty"), req.get("limit_price"),
                req.get("trigger_price"))
            reason, charges, needs = self._ex.preview(order_req, self._clock.now())
        return {"ok": reason is None, "reason": reason, "charges": charges, "needs": needs}

    @staticmethod
    def _change_refusal(user_id: str, note: str, stored: dict | None) -> Refused:
        if note == "Not your order":
            return Refused(404, "Order not found")
        if note == "Order not found":
            if stored is not None and stored["user_id"] == user_id:
                return Refused(409, "Order is not open")
            return Refused(404, "Order not found")
        return Refused(409, note)

    async def _change(self, user_id: str, order_id, call: Callable[[], Changes]) -> dict:
        async with self._lock:
            self._guard()
            # An order the engine no longer holds (pruned) is read from the database BEFORE the
            # engine call, so a failed read changes nothing (the call may close earlier days).
            stored = None
            if isinstance(order_id, str) and order_id not in self._ex.state.orders:
                async with self._db.connection() as conn:
                    stored = await store.get_order(conn, order_id)
            marks = self._day_marks()
            changes = self._engine(call)
            if changes.result is not None:
                row, refusal = self._order_row(changes.result), None
            else:
                row = None
                refusal = self._change_refusal(user_id, changes.notes[0], stored)
            events = await self._save_or_mark(changes, self._day_marks() != marks)
        await self._publish(events)
        if refusal is not None:
            raise refusal
        return row

    async def modify(self, user_id: str, order_id: str, qty=None, limit_price=None,
                     trigger_price=None) -> dict:
        return await self._change(user_id, order_id, lambda: self._ex.modify(
            order_id, user_id, self._clock.now(), qty=qty, limit_price=limit_price,
            trigger_price=trigger_price))

    async def cancel(self, user_id: str, order_id: str) -> dict:
        return await self._change(user_id, order_id,
                                  lambda: self._ex.cancel(order_id, user_id, self._clock.now()))

    # ---- feed and timers ----------------------------------------------------------------

    async def on_tick(self, symbol: str, ltp: float, at: dt.datetime) -> None:
        async with self._lock:
            self._guard()
            if at < self._live_from:
                return
            self._last_tick_at = at
            self._tick_times.append(at)
            self._trim_counters()
            marks = self._day_marks()
            changes = self._engine(lambda: self._ex.on_tick(PriceTick(symbol, ltp, at)))
            stored = self._ex.state.last_ticks.get(symbol)
            price = (stored.ltp, at) if stored is not None and stored.at == at else None
            # A stored price counts as a change only in the session.
            changed = (self._day_marks() != marks
                       or (price is not None and self._session.is_open(at)))
            events = await self._save_or_mark(changes, changed)
        if price is not None:
            await self._hub.publish_price(symbol, *price)
        await self._publish(events)

    async def on_time(self) -> None:
        async with self._lock:
            self._guard()
            marks = self._day_marks()
            changes = self._engine(lambda: self._ex.on_time(self._clock.now()))
            events = await self._save_or_mark(changes, self._day_marks() != marks)
        await self._publish(events)

    async def save_if_dirty(self) -> None:
        async with self._lock:
            self._guard()
            if self._dirty:
                await self._save(Changes())

    async def prune(self, day: dt.date) -> int:
        async with self._lock:
            self._guard()
            removed = self._engine(lambda: self._ex.prune(day))
            await self._save(Changes())
        return removed

    # ---- admin operations ---------------------------------------------------------------

    def _split_leaves_price_below_tick(self, symbol: str, num: int, den: int) -> bool:
        st, tick = self._ex.state, self._ex._config.tick
        last = st.last_ticks.get(symbol)
        if last is not None and round_half_tick(last.ltp * den / num, tick) < tick:
            return True
        return any(round(lot.price * den / num, 2) < tick
                   for (_, s), h in st.holdings.items() if s == symbol for lot in h.lots)

    async def apply_split(self, actor: str, symbol: str, kind: str, num: int, den: int,
                          ex_date: dt.date) -> dict:
        if symbol not in self._settings.universe:
            raise Refused(404, "Unknown symbol")
        if kind not in ("split", "bonus"):
            raise Refused(422, "Kind must be split or bonus")
        if not all(isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_RATIO
                   for v in (num, den)) or num == den:
            raise Refused(422, f"Ratio must be two different whole numbers from 1 to {MAX_RATIO}")
        async with self._lock:
            self._guard()
            now = self._clock.now()
            next_open = self._session.next_open(now)
            if next_open is None or ex_date != next_open.date():  # the next session's date
                raise Refused(409, "Apply this on the evening before the ex-date")
            # A resend after a dropped connection must not apply it twice for every user.
            async with self._db.connection() as conn:
                already = await store.corporate_action_on(conn, symbol, ex_date)
            if already is not None:
                raise Refused(409, f"{symbol} already has a {already} recorded for {ex_date}")
            if self._split_leaves_price_below_tick(symbol, num, den):
                raise Refused(422, "This ratio would push the price below one tick")
            changes = self._engine(lambda: self._ex.apply_split(symbol, num, den, now),
                                   status=422, detail="This ratio cannot be applied")
            if not changes.notes[0].startswith("Applied "):
                raise Refused(409, changes.notes[0])
            action: dict = {}

            async def record(conn: AsyncConnection) -> None:
                action.update(await store.record_corporate_action(
                    conn, symbol, kind, num, den, ex_date, actor, now))
                await store.audit(conn, actor, "corporate_action", symbol,
                                  {"kind": kind, "ratio_num": num, "ratio_den": den,
                                   "ex_date": ex_date.isoformat(),
                                   "holdings_changed": len(changes.holdings)})

            events = await self._save(changes, after=[record])
        await self._publish(events)
        return {"action": action, "holdings_changed": len(changes.holdings)}

    async def remove_user(self, user_id: str, actor: str) -> int:
        async with self._lock:
            self._guard()
            now = self._clock.now()
            removed = self._engine(lambda: self._ex.remove_user(user_id))

            async def deactivate(conn: AsyncConnection) -> None:
                await store.deactivate_user(conn, user_id, now)
                await store.cancel_open_orders(conn, user_id, now)

            async def audit(conn: AsyncConnection) -> None:
                await store.audit(conn, actor, "user.remove", user_id,
                                  {"wallets_removed": removed})

            await self._save(Changes(), before=[deactivate], after=[audit])
        await self._hub.disconnect_user(user_id, 4403, "Account removed")
        return removed

    async def reconfigure(self, new: AppSettings, actor: str, key: str) -> None:
        """The single path for every settings key: the settings row and an audit row are
        written (with the snapshot, unless catching up), and only then do the live settings,
        engine and session times change, so a failed save leaves them as they were."""
        if key not in DEFAULTS:
            raise Refused(422, f"Unknown setting: {key}")
        async with self._lock:
            if key not in NON_ENGINE_KEYS:
                self._guard()
            # Only the named key changes; any other field of `new` is ignored.
            new = dataclasses.replace(self._settings, **{key: getattr(new, key)})
            st = self._ex.state
            if key == "universe":
                removed = set(self._settings.universe) - set(new.universe)
                used = {o.symbol for o in st.orders.values() if o.status == Status.OPEN}
                used |= {s for _, s in st.positions} | {s for _, s in st.holdings}
                if removed & used:
                    raise Refused(409, f"Still in use: {', '.join(sorted(removed & used))}")
            if key == "mis_times" and self._session.is_open(self._clock.now()):
                raise Refused(409, "Change intraday times while the market is closed")
            value, now = new.to_json(key), self._clock.now()

            async def write(conn: AsyncConnection) -> None:
                await store.save_setting(conn, key, value, actor, now)
                await store.audit(conn, actor, "settings.update", key, {"value": value})

            # While catching up the snapshot is not rewritten: its saved_at is the gap start.
            await self._save(Changes(), after=[write], snapshot=not self._catching_up)
            self._settings = new
            if key in ("universe", "charges"):
                self._ex = Exchange(new.exchange_config(), self._session, _new_id, state=st)
            if key == "mis_times":
                self._session.mis_entry_cutoff = new.mis_times.entry_cutoff
                self._session.squareoff = new.mis_times.squareoff

    # ---- reads (no lock, no database) ---------------------------------------------------

    async def candles(self, symbol: str, day: dt.date) -> list[dict]:
        """Minute candles of `symbol` on `day`, from the provider at most once per 60 s per
        (symbol, day). A provider failure serves the cached copy if there is one."""
        if symbol not in self._settings.universe:
            raise Refused(404, "Unknown symbol")
        now, key = self._clock.now(), (symbol, day)
        cached = self._candle_cache.get(key)
        if cached is not None and now - cached[0] < CANDLE_REFRESH:
            return cached[1]
        try:
            self.note_request()
            bars = await self._provider.get_intraday_candles(symbol, day)
        except Exception as e:
            log.warning("candles failed: %s", type(e).__name__)
            if cached is not None:
                return cached[1]
            raise Refused(503, "Prices are not available right now") from None
        out = [{"t": b.t.isoformat(), "o": b.o, "h": b.h, "l": b.l, "c": b.c} for b in bars]
        for k in [k for k, (at, _) in self._candle_cache.items() if now - at >= CANDLE_REFRESH]:
            del self._candle_cache[k]
        self._candle_cache[key] = (now, out)
        return out

    async def saved_day(self, symbol: str, day: dt.date) -> list[dict]:
        """The minute candles of a saved (symbol, day) from the stock-days bucket; today (IST)
        with no saved file reads like `candles`; any other day is 404 "Day not saved"."""
        async with self._db.connection() as conn:
            path = await store.get_stock_day_path(conn, symbol, day)
        if path is None:
            if day == self._clock.now().date():
                return await self.candles(symbol, day)
            raise Refused(404, "Day not saved")
        try:
            raw = await self._storage.download(path.removeprefix(f"{BUCKET}/"))
            bars = json.loads(gzip.decompress(raw))["bars"]
            return [{"t": b["t"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
                    for b in bars]
        except Exception as e:
            log.warning("saved day failed: %s", type(e).__name__)
            raise Refused(503, "Saved day is not available right now") from None

    def note_request(self) -> None:
        """Count one provider call for feed_status (FeedLoop calls this too)."""
        self._request_times.append(self._clock.now())
        self._trim_counters()

    def _trim_counters(self) -> None:
        """Keep only the last minute of tick and request times."""
        cutoff = self._clock.now() - MINUTE
        for times in (self._tick_times, self._request_times):
            while times and times[0] <= cutoff:
                times.popleft()

    def delayed(self, now: dt.datetime) -> bool:
        """"Prices delayed" (Decision 5): the market is open, the feed is on and the service is
        not catching up, and no price was applied for 60 s or the provider is not logged in."""
        if (self._catching_up or not self._settings.feed_enabled
                or not self._session.is_open(now)):
            return False
        if self._login_status is not None and not self._login_status().get("logged_in"):
            return True
        return self._last_tick_at is None or now - self._last_tick_at > DELAYED_AFTER

    async def check_delayed(self) -> None:
        """Publish {"type": "feed", "delayed": ...} to every WebSocket when the flag changes."""
        flag = self.delayed(self._clock.now())
        if flag == self._delayed:
            return
        self._delayed = flag
        log.info("prices delayed" if flag else "prices live again")
        await self._hub.publish_feed(flag)

    def market(self) -> dict:
        now, ex = self._clock.now(), self._ex
        universe = []
        for symbol in self._settings.universe:
            tick = ex.state.last_ticks.get(symbol)
            universe.append({"symbol": symbol, "ltp": None if tick is None else tick.ltp,
                             "at": None if tick is None else tick.at.isoformat(),
                             "stale": ex.is_stale(symbol, now)})
        return {"open": self._session.is_open(now),
                "next_open": _iso(self._session.next_open(now)), "universe": universe,
                "delayed": self.delayed(now)}

    def feed_status(self) -> dict:
        now = self._clock.now()
        self._trim_counters()
        stale = ([s for s in sorted(self._settings.universe) if self._ex.is_stale(s, now)]
                 if self._session.is_open(now) else [])
        requests = (self._request_counter() if self._request_counter is not None
                    else len(self._request_times))
        return {"enabled": self._settings.feed_enabled, "provider": self._provider_name,
                "last_tick_at": _iso(self._last_tick_at),
                "ticks_last_minute": len(self._tick_times),
                "requests_last_minute": requests,
                "request_limit_per_minute": self._request_limit, "stale_symbols": stale,
                "delayed": self.delayed(now),
                "login": self._login_status() if self._login_status is not None else None,
                "live": self._live_status() if self._live_status is not None else None}
