# Practice Exchange Engine Implementation Plan (Phase 1, Plan 1 of 5)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A pure, deterministic Python engine that accepts practice orders, matches them against price ticks or
1-minute candles, applies charges, blocks and releases cash and shares, squares off intraday positions, and records
P&L. It has no network and no database.

**Architecture:** `Exchange` keeps an in-memory `ExchangeState`. Every public method returns a `Changes` object
listing every entity it touched (orders, fills, wallets, positions, holdings, trades), which Plan 2 saves in one
database transaction. Time always comes in as an argument (IST-aware `datetime`), never from the system clock, so
every test is reproducible. Calendar and tick rounding are reused from `nsecore`.

**Tech Stack:** Python ≥ 3.12 (the Mac has 3.14), standard library only, `pytest` for tests.

**Spec:** `docs/superpowers/specs/2026-12-07-phase1-design.md` (§6 Practice exchange, §13 data model).
Roadmap: `docs/superpowers/plans/2026-12-07-phase1-roadmap.md`.

## Global Constraints

- Repository root: `~/Desktop/Trader-App`. **`~/Desktop/trade/` is never modified** (copy from it only).
- Before the first commit, ask the owner which git name and email to commit as. **No `Co-Authored-By: Claude` or
  any Claude attribution** in commits.
- All datetimes are timezone-aware in IST (`engine.nsecore.IST`). A naive datetime raises `ValueError`.
- Money is `float`, rounded to 2 decimals whenever it is stored (the same convention as `nsecore`). Prices are
  multiples of the ₹0.05 tick.
- Values pinned by the spec: slippage **0.05 %**, tick **₹0.05**, MIS entry cutoff **15:00**, MIS square-off
  **15:10**, session **09:15–15:30 IST**, stale feed **60 s**, market-order cash buffer **1 %**.
- Intraday rates: brokerage 0.03 % capped at ₹20 per side, STT 0.025 % sell, exchange 0.00297 %, SEBI ₹10 per crore,
  stamp 0.003 % buy, GST 18 % on (brokerage + exchange + SEBI).
- Delivery rates: brokerage 0, STT 0.1 % buy and sell, exchange 0.00297 %, SEBI ₹10 per crore, stamp 0.015 % buy,
  GST 18 %.
- No order ever goes to a broker. This package imports nothing from the network.
- User-facing reject reasons are the exact strings listed in Task 4.

## Review Focus

1. **The 2027 holiday list is not loaded yet** (today is Dec 2026). From 1 Jan 2027, an order must be rejected with
   "Trading calendar for 2027 is not loaded", never accepted on a possible holiday. → Task 1 test
   `test_unknown_year_is_not_trading`, Task 4 test `test_rejects_when_calendar_missing`.
2. **A tick with the same timestamp as the order.** A market order must fill only on a tick strictly **after** it was
   placed. → Task 5 `test_market_ignores_tick_at_same_instant`.
3. **Gap past the 1 % buffer.** A market buy that would fill above its blocked cash must be cancelled with "Not enough
   free cash at the fill price", never leave cash negative. → Task 5 `test_market_buy_gap_beyond_buffer_cancels`.
4. **Float tick errors.** `100.10`, `100.15` and `3905.0` are valid; `100.07` is not, and `0.1 + 0.2` style noise must
   not reject a valid price. → Task 2 `test_tick_validation`.
5. **Shares disappearing under an open sell order** (MIS square-off took them). The order is cancelled with "No
   shares left to sell", not filled into a short position. → Task 6 `test_open_sell_cancelled_when_squared_off`.

---

## File structure

```
Trader-App/
  pyproject.toml              project + pytest config (packages: engine, backend)
  .gitignore
  engine/__init__.py
  engine/nsecore.py           verbatim copy of ~/Desktop/trade/lib/nsecore.py
  engine/data/nse_holidays.json  copy of ~/Desktop/trade/paper-trading/trader/state/nse_holidays.json
  engine/calendar.py          SessionClock, load_holidays
  backend/__init__.py
  backend/exchange/__init__.py   re-exports the public names below
  backend/exchange/models.py     enums, dataclasses, ExchangeState, Changes, ExchangeConfig
  backend/exchange/charges.py    Rates, INTRADAY, DELIVERY, leg_charges
  backend/exchange/rules.py      tick checks, fill prices, trigger tests
  backend/exchange/exchange.py   Exchange (place/modify/cancel/on_tick/on_time)
  backend/exchange/catchup.py    catch_up logic used by Exchange.catch_up
  backend/exchange/serialize.py  state_to_dict / state_from_dict
  tests/engine/test_calendar.py
  tests/exchange/conftest.py     shared fixtures (clock, config, ids, ist())
  tests/exchange/test_rules.py
  tests/exchange/test_charges.py
  tests/exchange/test_place.py
  tests/exchange/test_fills.py
  tests/exchange/test_session_end.py
  tests/exchange/test_catch_up.py
  tests/exchange/test_recorded_day.py
```

---

### Task 1: Project skeleton, `nsecore` copy and session clock

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `engine/__init__.py`, `engine/nsecore.py`, `engine/data/nse_holidays.json`,
  `engine/calendar.py`, `backend/__init__.py`, `tests/engine/test_calendar.py`

**Interfaces:**
- Produces:
  - `engine.calendar.load_holidays(path: str | None = None) -> dict[str, str]`: reads `engine/data/nse_holidays.json`
    (`{"holidays": {date: name}}`) merged over `nsecore.HOLIDAYS_2026`.
  - `engine.calendar.SessionClock(holidays: dict[str, str], mis_entry_cutoff: time = time(15, 0), squareoff: time = time(15, 10))`
    with methods `calendar_loaded(d: date) -> bool`, `is_trading_day(d: date) -> bool`, `is_open(now: datetime) -> bool`,
    `mis_entries_allowed(now) -> bool`, `squareoff_at(d: date) -> datetime`, `close_at(d: date) -> datetime`,
    `next_open(now) -> datetime | None`.

- [ ] **Step 1: Set up the repo.** In `~/Desktop/Trader-App`, run `git init`, create a venv (`python3 -m venv .venv`),
  and install pytest (`.venv/bin/pip install pytest`). `pyproject.toml` declares `name = "trader-app"`,
  `requires-python = ">=3.12"`, and `[tool.pytest.ini_options] testpaths = ["tests"]`, `pythonpath = ["."]`.
  `.gitignore`: `.venv/`, `__pycache__/`, `*.pyc`, `.env`, `.DS_Store`. Copy `nsecore.py` and the holidays JSON byte
  for byte.

- [ ] **Step 2: Write the failing tests** in `tests/engine/test_calendar.py`:

```python
import datetime as dt, pytest
from engine.calendar import SessionClock, load_holidays
from engine.nsecore import IST
def ist(s): return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
C = SessionClock(load_holidays())

def test_open_hours():
    assert not C.is_open(ist("2026-12-08 09:14"))
    assert C.is_open(ist("2026-12-08 09:15"))
    assert C.is_open(ist("2026-12-08 15:29"))
    assert not C.is_open(ist("2026-12-08 15:30"))

def test_weekend_and_holiday_closed():
    assert not C.is_open(ist("2026-12-12 10:00"))   # Saturday
    assert not C.is_open(ist("2026-12-25 10:00"))   # Christmas

def test_mis_cutoff():
    assert C.mis_entries_allowed(ist("2026-12-08 14:59"))
    assert not C.mis_entries_allowed(ist("2026-12-08 15:00"))

def test_unknown_year_is_not_trading():
    assert not C.calendar_loaded(dt.date(2027, 1, 4))
    assert not C.is_open(ist("2027-01-04 10:00"))

def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        C.is_open(dt.datetime(2026, 12, 8, 10, 0))

def test_next_open_skips_christmas():
    assert C.next_open(ist("2026-12-24 16:00")) == ist("2026-12-28 09:15")
```

- [ ] **Step 3: Run them to see them fail.** Run `.venv/bin/python -m pytest tests/engine -v`. Expected: FAIL (module
  `engine.calendar` not found).

- [ ] **Step 4: Implement `engine/calendar.py`.** Use `nsecore.OPEN` and `nsecore.CLOSE`. A year counts as loaded
  when any holiday date in the map is in that year. `is_open` is False when the calendar isn't loaded.
  `next_open` returns None if no loaded trading day is found within 30 days.

- [ ] **Step 5: Run the tests.** Same command. Expected: 6 passed.

- [ ] **Step 6: Commit.** Ask the owner for the git identity first (Global Constraints).
  `git add -A && git commit -m "chore: project skeleton, nsecore copy, session clock"`

---

### Task 2: Models and pricing rules

**Files:**
- Create: `backend/exchange/__init__.py`, `backend/exchange/models.py`, `backend/exchange/rules.py`,
  `tests/exchange/conftest.py`, `tests/exchange/test_rules.py`

**Interfaces:**
- Produces (`models.py`):
  - `Side(str, Enum)`: `BUY`, `SELL`. `Product`: `MIS`, `CNC`. `OrderType`: `MARKET`, `LIMIT`, `SL`, `SLM = "SL-M"`.
    `Status`: `OPEN`, `FILLED`, `CANCELLED`, `REJECTED`. The spec's `PENDING` is momentary and not stored.
  - `@dataclass(frozen=True) PriceTick(symbol: str, ltp: float, at: datetime)`
  - `@dataclass(frozen=True) OrderRequest(user_id, wallet_id, client_order_id, symbol, side, product, type, qty: int, limit_price: float | None = None, trigger_price: float | None = None)`
  - `@dataclass Order(id, user_id, wallet_id, client_order_id, symbol, side, product, type, qty, limit_price, trigger_price, status, placed_at, updated_at, triggered: bool = False, blocked_cash: float = 0.0, reject_reason: str | None = None, square_off: bool = False)`
  - `@dataclass Fill(id, order_id, user_id, wallet_id, symbol, side, product, qty, price, ltp, at, source: str, charges: dict)`,
    where `source` is `"live"` or `"catch_up"`.
  - `@dataclass Lot(qty: int, price: float, charges: float)` (remaining buy-leg charges for this lot)
  - `@dataclass Wallet(id, user_id, start_amount: float, cash: float, blocked_cash: float = 0.0)`, property `free_cash`
  - `@dataclass Position(wallet_id, user_id, symbol, lots: list[Lot])` (MIS) and `Holding` (same fields, CNC), each
    with properties `qty` and `avg_price`
  - `@dataclass Trade(id, user_id, wallet_id, symbol, product, qty, buy_price, sell_price, buy_charges, sell_charges, gross, net, sell_fill_id, closed_at)`
  - `@dataclass ExchangeState(wallets: dict[str, Wallet], orders: dict[str, Order], positions: dict[tuple[str, str], Position], holdings: dict[tuple[str, str], Holding], last_ticks: dict[str, PriceTick], squared_off_days: set[str], closed_days: set[str])`,
    with `ExchangeState.empty()`
  - `@dataclass Changes(orders, fills, wallets, positions, holdings, trades, notes)`: lists, all defaulting empty.
    `merge(other) -> Changes` de-duplicates by identity, keeping the latest.
  - `@dataclass(frozen=True) ExchangeConfig(universe: frozenset[str], tick: float = 0.05, slippage_pct: float = 0.05, market_buffer_pct: float = 1.0, stale_seconds: int = 60, intraday: Rates = INTRADAY, delivery: Rates = DELIVERY)`
    (`Rates` comes from Task 3; until then, define `ExchangeConfig` without the two rate fields and add them in Task 3.)
- Produces (`rules.py`):
  - `on_tick(price: float, tick: float = 0.05) -> bool`: true when within 1e-6 of a multiple
  - `buy_fill(ltp, slippage_pct, tick) -> float` = `round_up_tick(ltp * (1 + pct/100))`
  - `sell_fill(ltp, slippage_pct, tick) -> float` = `round_down_tick(ltp * (1 - pct/100))`
  - `stop_triggered(side, trigger, ltp) -> bool`: BUY when `ltp >= trigger`, SELL when `ltp <= trigger`
  - `limit_fill(side, limit, ltp) -> float | None`: BUY gives `min(limit, ltp)` if `ltp <= limit`, SELL gives
    `max(limit, ltp)` if `ltp >= limit`, otherwise None
- `conftest.py` fixtures: `req(client_id, symbol, side, product, type, qty, limit=None, trigger=None, user="u1", wallet="w1")`
  builds an `OrderRequest` from strings. `ids` makes the first wallet `"w1"`, because `open_wallet` uses
  `new_id("w")`. Also the `ist(s)` helper, `clock` (SessionClock with loaded holidays), `config`
  (`ExchangeConfig(frozenset({"TCS", "INFY", "HAL"}))`), and `ids` (a counter: `new_id(prefix) -> f"{prefix}{n}"`).

- [ ] **Step 1: Write the failing tests** (`tests/exchange/test_rules.py`):

```python
from backend.exchange.rules import on_tick, buy_fill, sell_fill, stop_triggered, limit_fill
from backend.exchange.models import Side

def test_tick_validation():
    assert on_tick(100.10) and on_tick(100.15) and on_tick(3905.0) and on_tick(0.1 + 0.2 + 99.7)
    assert not on_tick(100.07)

def test_fill_prices_go_against_the_user():
    assert buy_fill(500.0, 0.05, 0.05) == 500.25
    assert sell_fill(500.0, 0.05, 0.05) == 499.75
    assert buy_fill(3133.0, 0.05, 0.05) == 3134.6      # 3134.5665 rounded up to the tick
    assert sell_fill(3097.7, 0.05, 0.05) == 3096.15    # same as the robot's TIMKEN stop fill

def test_triggers_and_limits():
    assert stop_triggered(Side.SELL, 490.0, 490.0) and not stop_triggered(Side.SELL, 490.0, 490.05)
    assert stop_triggered(Side.BUY, 510.0, 510.0) and not stop_triggered(Side.BUY, 510.0, 509.95)
    assert limit_fill(Side.BUY, 500.0, 499.5) == 499.5 and limit_fill(Side.BUY, 500.0, 500.05) is None
    assert limit_fill(Side.SELL, 530.0, 531.0) == 531.0 and limit_fill(Side.SELL, 530.0, 529.95) is None
```

- [ ] **Step 2: Run them to see them fail.** Run `.venv/bin/python -m pytest tests/exchange/test_rules.py -v`.
  Expected: FAIL (import error).
- [ ] **Step 3: Implement `models.py` and `rules.py`** with the signatures above. `rules.py` imports
  `round_up_tick` and `round_down_tick` from `engine.nsecore`.
- [ ] **Step 4: Run the tests.** Expected: 3 passed.
- [ ] **Step 5: Commit.** `git commit -am "feat(exchange): models and pricing rules"` (with `git add` for the new files)

---

### Task 3: Charges per order leg

**Files:**
- Create: `backend/exchange/charges.py`, `tests/exchange/test_charges.py`
- Modify: `backend/exchange/models.py` (add the `intraday` and `delivery` fields to `ExchangeConfig`)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) Rates(brokerage_pct, brokerage_cap_inr, stt_buy_pct, stt_sell_pct, exchange_txn_pct, sebi_per_crore_inr, stamp_buy_pct, gst_pct)`
  - `INTRADAY = Rates(0.03, 20, 0.0, 0.025, 0.00297, 10, 0.003, 18)`
  - `DELIVERY = Rates(0.0, 0, 0.1, 0.1, 0.00297, 10, 0.015, 18)`
  - `leg_charges(side: Side, qty: int, price: float, rates: Rates) -> dict` with keys `brokerage, stt, exchange_txn, sebi, stamp, gst, total`,
    each rounded to 2 decimals. Brokerage is `min(cap, value × pct)`, or 0 when the cap is 0. GST is charged on
    brokerage + exchange + SEBI, computed before rounding.

- [ ] **Step 1: Write the failing tests:**

```python
from engine import nsecore
from backend.exchange.charges import leg_charges, INTRADAY, DELIVERY
from backend.exchange.models import Side

def test_intraday_legs_match_nsecore_round_trip():
    cfg = nsecore.load_config("/nonexistent.json")
    for qty, b, s in [(10, 500.0, 510.0), (15, 3133.1, 3096.15), (9, 5462.75, 5445.75)]:
        legs = leg_charges(Side.BUY, qty, b, INTRADAY)["total"] + leg_charges(Side.SELL, qty, s, INTRADAY)["total"]
        assert abs(legs - nsecore.intraday_costs(qty, b, s, cfg)["total"]) <= 0.02

def test_delivery_buy_leg():
    c = leg_charges(Side.BUY, 10, 500.0, DELIVERY)
    assert c["brokerage"] == 0 and c["stt"] == 5.0 and c["stamp"] == 0.75 and c["total"] == 5.93

def test_brokerage_cap():
    assert leg_charges(Side.BUY, 1000, 3000.0, INTRADAY)["brokerage"] == 20
```

- [ ] **Step 2: Run them to see them fail.** Run `.venv/bin/python -m pytest tests/exchange/test_charges.py -v`.
  Expected: FAIL.
- [ ] **Step 3: Implement `charges.py`** and add `intraday: Rates = INTRADAY` and `delivery: Rates = DELIVERY` to
  `ExchangeConfig`.
- [ ] **Step 4: Run the tests.** Expected: 3 passed.
- [ ] **Step 5: Commit.** `feat(exchange): per-leg intraday and delivery charges`

---

### Task 4: Placing, modifying and cancelling orders (no fills yet)

**Files:**
- Create: `backend/exchange/exchange.py`, `tests/exchange/test_place.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `Exchange(config: ExchangeConfig, clock: SessionClock, new_id: Callable[[str], str], state: ExchangeState | None = None)`
  - `open_wallet(user_id: str, amount: float, now: datetime) -> Changes` (creates and returns the wallet; used by
    Plan 2 and by tests)
  - `place(req: OrderRequest, now: datetime) -> Changes`
  - `modify(order_id: str, user_id: str, now: datetime, qty: int | None = None, limit_price: float | None = None, trigger_price: float | None = None) -> Changes`
  - `cancel(order_id: str, user_id: str, now: datetime) -> Changes`
  - `is_stale(symbol: str, now: datetime) -> bool`: True when there's no tick or the last tick is more than
    `stale_seconds` old
  - `state` (read-only property)
- **Validation order and exact reject strings.** The first failure wins. A rejected order is stored with
  `status=REJECTED`:
  0. Duplicate `(user_id, client_order_id)`: return `Changes(orders=[existing], notes=["duplicate"])`, with no new
     order created.
  1. `qty` not an int or < 1 → `"Quantity must be a whole number of at least 1"`
  2. symbol not in `config.universe` → `"Symbol not in the playground list"`
  3. Missing prices: LIMIT needs a limit price, SL needs both, SL-M needs a trigger → `"Limit price is required"` /
     `"Trigger price is required"`
  4. A price not on the tick → `"Price must be a multiple of ₹0.05"`
  5. `not clock.calendar_loaded(now.date())` → `"Trading calendar for {year} is not loaded"`
  6. `not clock.is_open(now)` → `"Market closed"`
  7. MIS BUY when `not clock.mis_entries_allowed(now)` → `"Intraday entries close at 15:00"`. MIS SELL at or after
     15:10 → `"Intraday positions are being squared off"`
  8. `is_stale(symbol, now)` → `"Price not live right now"`
  9. Stop orders: a SELL trigger must be below the last price and a BUY trigger above it, otherwise
     `"Trigger price already crossed"`. For SL SELL the limit must be ≤ trigger, and for SL BUY ≥ trigger, otherwise
     `"Limit must be on the far side of the trigger"`
  10. BUY: blocked cash > `wallet.free_cash` → `"Not enough free cash"`. Blocked cash is `qty × price` plus the
      estimated buy-leg charges, where price is the limit (LIMIT/SL), the trigger × 1.01 (SL-M), or the last price × 1.01
      (MARKET).
  11. SELL: `qty` > shares held (Position for MIS, Holding for CNC) minus qty in this wallet's other OPEN sells of that
      symbol and product → `"Not enough shares to sell"`
- **Accept:** `status=OPEN`, block the cash (BUY) on the wallet and the order. Return the order and the wallet in
  `Changes`.
- **Cancel / modify:** only the order's owner, and only while OPEN, otherwise `"Order is not open"` /
  `"Not your order"` (returned in `Changes.notes`, order unchanged). Modify re-runs checks 1, 3, 4, 6 and 8–11 for the
  new values, then re-blocks the cash. MARKET orders cannot be modified.

- [ ] **Step 1: Write the failing tests** (`tests/exchange/test_place.py`), using a helper
  `ex = Exchange(config, clock, ids)`, `w = ex.open_wallet("u1", 100000, t).wallets[0].id` and a fresh tick
  `ex.on_tick(PriceTick("TCS", 3900.0, t))`. `on_tick` is added in Task 5; until then, set
  `ex.state.last_ticks["TCS"]` directly.

```python
def test_limit_buy_blocks_cash(...):
    ch = ex.place(req("c1", "TCS", "BUY", "MIS", "LIMIT", 10, limit=3890.0), ist("2026-12-08 10:00"))
    o = ch.orders[0]
    assert o.status == Status.OPEN
    assert round(ex.state.wallets[w].blocked_cash, 2) == round(38900 + leg_charges(Side.BUY, 10, 3890.0, INTRADAY)["total"], 2)

def test_duplicate_client_id_returns_same_order(...): ...      # same id, notes == ["duplicate"], one order in state
def test_rejects_when_calendar_missing(...):                   # 2027-01-04 10:00 → "Trading calendar for 2027 is not loaded"
def test_rejects_market_closed(...):                           # 2026-12-08 15:30 → "Market closed"
def test_mis_buy_after_1500_rejected(...):                     # 15:00 → "Intraday entries close at 15:00"
def test_stale_price_rejected(...):                            # last tick 61 s old → "Price not live right now"
def test_not_enough_cash(...):                                 # wallet 10000, buy 10 TCS LIMIT 3890 → "Not enough free cash"
def test_cannot_sell_unheld_shares(...):                       # CNC SELL 1 TCS with no holding → "Not enough shares to sell"
def test_sell_stop_above_price_rejected(...):                  # SL-M SELL trigger 3950 with LTP 3900 → "Trigger price already crossed"
def test_cancel_releases_cash(...):                            # blocked_cash returns to 0, status CANCELLED
def test_modify_reblocks(...):                                 # limit 3890 → 3880 changes blocked cash accordingly
def test_cannot_cancel_others_order(...):                      # notes == ["Not your order"]
```

  Write each one in full, with the exact strings above.
- [ ] **Step 2: Run them to see them fail.** Run `.venv/bin/python -m pytest tests/exchange/test_place.py -v`.
  Expected: FAIL.
- [ ] **Step 3: Implement `Exchange.__init__`, `open_wallet`, `place`, `modify`, `cancel` and `is_stale`.**
- [ ] **Step 4: Run the tests.** Expected: all passed.
- [ ] **Step 5: Commit.** `feat(exchange): order placement, validation, cancel and modify`

---

### Task 5: Fills on live ticks, wallet, positions, holdings and P&L

**Files:**
- Modify: `backend/exchange/exchange.py`
- Create: `tests/exchange/test_fills.py`

**Interfaces:**
- Produces: `Exchange.on_tick(tick: PriceTick) -> Changes`. It stores the tick in `state.last_ticks`, then checks
  that symbol's OPEN orders in order of `placed_at`.
- **Rules:**
  - MARKET fills only when `tick.at > order.placed_at`, at `buy_fill` / `sell_fill` of the tick's LTP.
  - SL-M: when `stop_triggered`, fill like MARKET on the same tick.
  - SL: when `stop_triggered`, set `triggered=True`, then apply the limit rule on the same tick.
  - LIMIT, and a triggered SL: `limit_fill`.
- **BUY fill:** release `order.blocked_cash`. Cost = `qty × price + buy-leg charges`. If the cost is more than
  `free_cash` after the release, cancel the order with `reject_reason = "Not enough free cash at the fill price"` and
  don't fill. Otherwise `cash -= cost`, and append a `Lot(qty, price, charges)` to the Position (MIS) or Holding
  (CNC).
- **SELL fill:** if the shares available are fewer than `qty`, cancel with `"No shares left to sell"`. Otherwise
  `cash += qty × price − sell-leg charges`, and take lots **FIFO**. For each lot consumed (or part of a lot), emit a
  `Trade` with `buy_charges` = that lot's charges in proportion to the qty taken and `sell_charges` in proportion to
  its share of the sell qty. `gross = qty × (sell − buy)`, `net = gross − buy_charges − sell_charges`. Each value is
  rounded to 2 decimals.
- A fill sets `status=FILLED` and `updated_at=tick.at`, and records a `Fill` with `source="live"`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_market_ignores_tick_at_same_instant(...):
    # placed at 10:00:00 with tick at 10:00:00 → still OPEN; tick at 10:00:02 → FILLED at buy_fill(ltp)
def test_market_buy_then_market_sell_round_trip(...):
    # buy 10 TCS @ tick 3900 → fill 3901.95; sell @ tick 3920 → fill 3918.0
    # one Trade: gross == 10*(3918.0-3901.95) == 160.5; net == gross - buy_charges - sell_charges
    # wallet cash == 100000 - 39019.5 - buy_total + 39180.0 - sell_total (rounded 2)
def test_limit_buy_fills_at_better_price(...):   # limit 3890, tick 3885 → fill 3885.0
def test_slm_sell_triggers_and_fills_with_slippage(...):  # hold 10, trigger 3850, tick 3849.0 → fill sell_fill(3849.0) == 3847.05
def test_sl_becomes_limit(...):                   # SL SELL trigger 3850 limit 3845; tick 3849 → fills at 3849.0 (≥ limit)
def test_market_buy_gap_beyond_buffer_cancels(...):  # wallet sized so the blocked cash (LTP 1000×1.01) just fits; next tick 1100 → CANCELLED "Not enough free cash at the fill price"; cash unchanged
def test_fifo_two_lots_one_sell(...):             # buy 5 @ 100, buy 5 @ 110, sell 7 @ 120 → trades qty 5 and 2, buy prices 100 and 110
def test_cnc_buy_goes_to_holdings(...):           # holding qty 10, no MIS position
```

  Write each one in full. Compute expected values with `leg_charges`, not by hand, except the prices shown.
- [ ] **Step 2: Run them to see them fail.** Run `.venv/bin/python -m pytest tests/exchange/test_fills.py -v`.
  Expected: FAIL.
- [ ] **Step 3: Implement `on_tick`** and the fill helpers in `exchange.py`.
- [ ] **Step 4: Run the whole suite.** Run `.venv/bin/python -m pytest -v`. Expected: all passed.
- [ ] **Step 5: Commit.** `feat(exchange): live fills, wallet, positions, holdings, FIFO P&L`

---

### Task 6: End of session: MIS square-off at 15:10 and close at 15:30

**Files:**
- Modify: `backend/exchange/exchange.py`
- Create: `tests/exchange/test_session_end.py`

**Interfaces:**
- Produces: `Exchange.on_time(now: datetime) -> Changes`. Plan 2/3 call it about every 5 seconds. It is idempotent
  per day through `state.squared_off_days` and `state.closed_days`.
- **At or after 15:10** on a trading day (once): cancel every OPEN MIS order (BUY and SELL), releasing cash. For each
  MIS position with qty > 0, create a system MARKET SELL order with `square_off=True` and
  `client_order_id=f"squareoff-{date}-{symbol}-{wallet_id}"`, placed at `now`. It fills on the next tick, as in
  Task 5.
- **At or after 15:30** (once): any square-off order still OPEN fills at `sell_fill(last known LTP)`, with
  `Changes.notes` containing `"Square-off used the last known price"`. Then every other OPEN order is cancelled with
  reason `"Day ended"`, and its cash is released.

- [ ] **Step 1: Write the failing tests:**

```python
def test_squareoff_creates_sell_and_fills_on_next_tick(...):   # MIS pos 10 TCS; on_time(15:10:00); tick 15:10:03 → position qty 0, Trade recorded
def test_squareoff_is_once_per_day(...):                       # second on_time(15:10:05) creates no new orders
def test_open_sell_cancelled_when_squared_off(...):           # an OPEN MIS LIMIT SELL is CANCELLED at 15:10; no short position ever
def test_close_fills_leftover_squareoff_at_last_price(...):   # no tick after 15:10; on_time(15:30) → filled at sell_fill(last ltp), note present
def test_close_cancels_open_orders_and_releases_cash(...):    # OPEN CNC LIMIT BUY → CANCELLED "Day ended", blocked_cash 0
def test_cnc_holdings_survive_close(...):                     # holding qty unchanged after 15:30
```

- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement `on_time`.**
- [ ] **Step 4: Run the whole suite.** Expected: all passed.
- [ ] **Step 5: Commit.** `feat(exchange): MIS square-off and end-of-day close`

---

### Task 7: Catch-up after the backend was offline

**Files:**
- Create: `backend/exchange/catchup.py`, `tests/exchange/test_catch_up.py`
- Modify: `backend/exchange/exchange.py` (add `catch_up`, which delegates to `catchup.py`)

**Interfaces:**
- Consumes: `engine.nsecore.Bar(t, o, h, l, c, v)` (`t` = the minute's start in IST).
- Produces: `Exchange.catch_up(symbol: str, bars: list[Bar], gap_start: datetime, gap_end: datetime) -> Changes`
- **Algorithm** (spec §6, "when the backend was offline"; worst case for the user). Process the bars with
  `gap_start <= bar.t < gap_end` in time order. For each bar:
  1. If `bar.t.time() >= 15:10`: cancel the OPEN MIS orders for **this symbol** and sell every MIS position in it at
     `sell_fill(bar.o)` (`square_off=True`). `catch_up` does **not** touch `squared_off_days`. Plan 3 calls
     `on_time(now)` after catching up every symbol, which squares off anything left (symbols with no candles) and marks
     the day.
  2. The OPEN orders for this symbol, ordered **stops first (SL, SL-M), then LIMIT, then MARKET**, each group by
     `placed_at`:
     - SL-M / un-triggered SL: SELL triggers when `bar.l <= trigger`, BUY when `bar.h >= trigger`. SL-M fills at
       `sell_fill(min(trigger, bar.o))` or `buy_fill(max(trigger, bar.o))`. SL only sets `triggered=True`, so its
       limit applies **from the next bar**.
     - LIMIT and triggered SL: BUY fills at the limit when `bar.l <= limit`, SELL fills at the limit when
       `bar.h >= limit`.
     - MARKET placed before `gap_start`: fills at `buy_fill(bar.o)` / `sell_fill(bar.o)` on the first bar.
     - The same cash and shares checks and cancel reasons as Task 5.
  3. Fills have `source="catch_up"` and `at=bar.t`. Add the note
     `"Filled while the practice exchange was offline, using minute prices."` once per affected order.
  4. After the last bar, set `last_ticks[symbol] = PriceTick(symbol, last_bar.c, last_bar.t + 1 minute)`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_limit_fills_at_limit_when_low_touches(...):      # LIMIT BUY 3890; bar l=3888 → fill 3890.0, source catch_up
def test_stop_fills_at_worse_of_trigger_and_open(...):    # SL-M SELL 3850; bar o=3840 l=3835 → fill sell_fill(3840)
def test_stop_before_target_in_same_minute(...):          # hold 10; LIMIT SELL 5 @3950 + SL-M SELL 5 @3850; bar o=3900 h=3960 l=3840 → stop fill first at sell_fill(3850) == 3848.05, then target at 3950.0; fills list order [stop, target]
def test_sl_limit_applies_from_next_bar(...):             # SL SELL trig 3850 lim 3848; bar1 l=3845 → triggered only; bar2 h=3849 → fill 3848.0
def test_missed_squareoff_uses_1510_open(...):            # MIS pos; bars 15:09 and 15:10 (o=3910) → sell_fill(3910)
def test_bars_outside_gap_ignored(...):                   # a bar at gap_end is not processed
def test_note_added_once_per_order(...)
```

- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement `catchup.py` and `Exchange.catch_up`.**
- [ ] **Step 4: Run the whole suite.** Expected: all passed.
- [ ] **Step 5: Commit.** `feat(exchange): catch-up from 1-minute candles after downtime`

---

### Task 8: Recorded-day test and state save/restore

**Files:**
- Create: `backend/exchange/serialize.py`, `tests/exchange/test_recorded_day.py`
- Modify: `backend/exchange/__init__.py` (export `Exchange`, `ExchangeConfig`, `ExchangeState`, `Changes`,
  `OrderRequest`, `PriceTick`, the enums, `state_to_dict`, `state_from_dict`)

**Interfaces:**
- Produces: `state_to_dict(state: ExchangeState) -> dict` (JSON-safe; datetimes as ISO strings with offset, enums
  as values, tuple keys as `"wallet|symbol"`) and `state_from_dict(d: dict) -> ExchangeState`. Plan 2 uses these to
  restart the engine.

- [ ] **Step 1: Write the failing tests.** The test builds a deterministic tick stream for TCS, INFY and HAL from
  09:15 to 15:30 on 2026-12-08: ticks every 2 seconds, price = base + 5 × sin(i/40), rounded to the tick. Three
  users run a script of orders: market buy/sell, a limit that fills, a limit that never fills, an SL-M stop that
  triggers, an MIS position left open for square-off, and one CNC buy held. The script calls `on_tick` for each tick
  and `on_time` every 5 seconds.

```python
def test_day_is_deterministic():            # run twice → state_to_dict equal
def test_cash_is_conserved():               # per wallet: start - Σ buy cost + Σ sell proceeds - Σ charges == cash (±0.01)
def test_blocked_cash_matches_open_orders(): # wallet.blocked_cash == Σ open orders' blocked_cash (0 after close)
def test_no_negative_cash_or_shares():
def test_no_mis_left_after_close():
def test_state_round_trip():                # state_from_dict(state_to_dict(s)) then continue the day → same result as uninterrupted
```

- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement `serialize.py`** and update `__init__.py`.
- [ ] **Step 4: Run the whole suite.** Run `.venv/bin/python -m pytest -v`. Expected: all passed, 0 warnings about
  naive datetimes.
- [ ] **Step 5: Commit.** `test(exchange): recorded-day invariants and state save/restore`

---

## After this plan

Plan 2 (Supabase schema + backend API) is written next. It uses the names in the Interfaces blocks above.
