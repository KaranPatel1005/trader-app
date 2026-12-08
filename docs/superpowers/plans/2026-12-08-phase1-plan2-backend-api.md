# Phase 1 Plan 2 — Supabase Schema + Backend API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A FastAPI backend that puts the Plan 1 practice exchange behind Supabase login: Postgres tables with
row-level security, order/wallet/admin routes, each engine call saved with its snapshot in one transaction, a
per-user WebSocket, and a fake price feed standing in for Groww.

**Architecture:** One `ExchangeService` owns the single `Exchange`, behind one `asyncio.Lock`. Every
money-changing call runs the engine, turns its `Changes` into rows, and writes the rows plus `state_to_dict`
in one psycopg transaction over a direct Postgres connection. If that write fails, the engine is rebuilt from
the last saved snapshot. The browser reads its own rows straight from Supabase (RLS: `user_id = auth.uid()`)
and calls the backend for every write. Prices come from a `MarketDataProvider`. Plan 2 ships
`FakeProvider`, a deterministic random walk; Plan 3 adds `GrowwProvider` behind the same three methods.

**Tech Stack:** Python 3.14 (`.venv`, managed with uv), FastAPI 0.165, uvicorn[standard] 0.56,
pydantic-settings 2.16, psycopg[binary,pool] 3.3, pyjwt[crypto] 2.15, httpx2 2.18, pytest 9.2 +
pytest-asyncio 1.5. Supabase Postgres 17 with SQL migrations in `supabase/migrations/`.

**Spec:** `docs/superpowers/specs/2026-12-07-phase1-design.md` (§5, §6, §7, §9, §11, §13, §14, §15). Engine
host contract: `backend/exchange/README.md`. Plan 1 rulings:
`docs/superpowers/plans/2026-12-07-phase1-plan1-rulings.md`.

## Global Constraints

- **No real order ever reaches a broker.** `MarketDataProvider` has exactly `get_ltp`, `get_quote` and
  `get_intraday_candles`, and no order, portfolio or funds method (spec §2, §7).
- **Secrets never go in git, logs, test output or the browser.** `.env` stays gitignored. Settings hold
  secrets as `SecretStr`. No log line contains a token, a key or a connection string. The owner pastes real
  values into `.env` themselves (spec §3, §16).
- **One user never sees another user's data** (spec §2). Every user table has RLS
  `to authenticated using ((select auth.uid()) = user_id)` for reads. `anon` gets nothing. `authenticated`
  gets no insert, update or delete on any table except its own `lesson_progress` rows (spec §5, §13).
- **All money-changing actions go through the backend** with the user's Supabase token in an
  `Authorization: Bearer` header (spec §5, §14). CORS allows only `WEB_ORIGIN`.
- **Engine host contract** (`backend/exchange/README.md`, verbatim rules):
  1. One writer: one lock around every engine call, and the `Changes` serialised before the lock is released.
  2. `new_id` returns `str(uuid.uuid4())`.
  3. `state_to_dict(ex.state)` is saved in the **same DB transaction** as the rows from that call's `Changes`.
  4. On startup, `catch_up_many` runs over the whole offline gap first, with `gap_end` on a whole minute.
  5. The caller is answered from `Changes.result`, never `orders[0]`.
  6. `(user_id, client_order_id)` is unique in Postgres. A retry of a pruned id is answered from the database.
- **Times are IST.** Session 09:15–15:30. MIS entries close at 15:00, square-off is at 15:10, and orders still
  open at 15:30 are cancelled (spec §6).
- **Wallet amounts:** presets ₹50,000 / ₹1,00,000 / ₹5,00,000 / ₹10,00,000, or a custom amount between
  ₹10,000 and ₹1,00,00,000 (limits editable by the admin), checked on first wallet **and** on reset. Old
  wallets are archived, never deleted. A reset is refused while orders are open or positions are held (spec
  §9), and also while holdings are held (Decision 8).
- **Invites** expire after 7 days by default (spec §9). Public sign-up stays disabled.
- **Market data budget:** the backend never makes a provider call per user (spec §7).
- **Tests:** `uv run pytest -q -W error` passes with **0 skipped** once `TEST_DATABASE_URL` is set. DB tests
  run inside one outer transaction that is always rolled back, so they never leave rows behind and never
  commit. `TEST_DATABASE_URL` must be a **separate, empty** database: a second free Supabase project, never
  the one in `DATABASE_URL`. The test fixtures refuse to run otherwise.
- **No test reads the owner's `.env`** except `tests/db/conftest.py`, which reads only `TEST_DATABASE_URL`
  and `DATABASE_URL` (only to compare them, never printed).
  Every other test builds `Settings(_env_file=None, ...)`. No test calls a real Supabase Auth endpoint.
  pytest runs with `--tb=short`, so failure reports never print function arguments such as connection
  strings, and connection errors are re-raised as `RuntimeError("Could not connect …: <ExceptionType>")
  from None`.
- **Repo rules:** commit as `KaranPatel1005 <kgkaran97@gmail.com>` (repo-local config), with no Claude
  attribution. Never modify `~/Desktop/trade/`.

## Decisions this plan makes (spec gaps and conflicts)

1. **Writes use a direct Postgres connection** (psycopg, Supabase "Session pooler" string, port 5432), not
   the REST API. Each REST call is its own transaction, so it cannot write rows and the snapshot together. The
   connection string is held as secretly as the service key. The Supabase **secret key** (`sb_secret_…`, in
   the `apikey` header only) is used only for the two Auth admin calls.
2. **Status `PENDING` is never stored.** The engine answers OPEN or REJECTED immediately. The UI calls OPEN
   orders "pending".
3. **The §13 columns are extended** with what the engine produces:
   - `orders` gets triggered, blocked_cash, square_off and seq. Its symbol, side, product and type may be null
     on REJECTED rows. The `(user_id, client_order_id)` uniqueness is a partial unique index
     `where not square_off`, matching the engine's own duplicate rule (system square-off ids live apart from
     user ids).
   - `fills` gets symbol, side, product, charges and source.
   - `trades` gets sell_fill_id, `opened_at` (the entry time of the FIFO lot it closes, which the trade-detail
     chart needs; Task 2 adds it to the engine's `Trade`), the prices, and a charges json of
     `{buy, sell, total}`.
   - `positions` and `holdings` drop `product`: positions are always MIS and holdings always CNC.
   - `profiles` gets email and created_at. `invites` gets role, user_id and created_at. `settings` gets
     updated_by. `corporate_actions` stores the ratio as `ratio_num` and `ratio_den`.
   - Two tables are added: `exchange_state` (the snapshot; RLS on with no policy, so only the service can
     read it) and `backend_endpoint` (spec §14; readable by any signed-in user). The migration runner keeps
     its bookkeeping in a `private` schema that the REST API does not expose.
4. **Invite links:** Supabase advises keeping the email-link lifetime at 1 day or less, and that one setting
   also controls password-recovery links. So the 7-day expiry lives in `invites.expires_at`. **Copy link**
   asks Supabase for a fresh link every time while the invite is valid; each link works for up to 24 hours.
   Links redirect to `{WEB_ORIGIN}/welcome` (Plan 4's set-password page).
5. **WebSocket login:** browsers cannot set an `Authorization` header on a WebSocket, and a token in the URL
   ends up in logs. So the first message carries the token. The handshake is refused unless `Origin` equals
   `WEB_ORIGIN` (CORS does not cover WebSockets). The socket is closed when the token expires or the user is
   disabled.
6. **Admin screens read through the backend**, not through RLS admin policies, so no policy ever grants
   cross-user reads.
7. **Disabled users** get 403 on every authenticated route and on the WebSocket. They are also banned in
   Supabase Auth so their session cannot refresh (enable lifts the ban). Their open orders are left alone, and
   the 15:30 close cancels DAY orders. Admins cannot disable or delete themselves.
8. **Reset** also requires no holdings (CNC shares would be stranded in the archived wallet). The engine gets
   `retire_wallet`, which removes the old wallet and its finished orders from the in-memory state (they are
   already in Postgres). The DB row is marked `active=false, archived_at=now`.
9. **Deleting a user** removes them from the engine (`remove_user`). In the same transaction as that snapshot
   it disables their profile and deactivates their wallets, and their sockets are closed. Only then is the
   Auth admin delete called, which cascades the user's rows. If that call fails, the user gets 403 rather than
   errors, and repeating the delete is safe.
10. **Corporate actions** (`apply_split`) are refused unless all of these hold:
    - the market is closed
    - the ex-date is the next trading day (so the admin applies it on the evening before)
    - the symbol has no OPEN orders and no MIS positions
    - every **lot** stays a whole number of shares (the spec defines no cash-in-lieu)
    - no lot grows past the engine's 10,000,000-share limit

    The ratio `num:den` means every `den` old shares become `num`: a 2:1 split is `num=2, den=1`, and a 1:1
    bonus is also `2:1`. Both numbers are 1–1000.
11. **Catch-up waits for whole minutes** (engine README rule 4). At startup the service computes B, the next
    whole minute after now, and replays `[saved_at, B)` only once B has passed (plus 5 s), so B's last minute
    has a candle. Live ticks are applied only from B (`service.live_from`). Until the replay succeeds, the
    service is "catching up": **every** call that changes the engine or saves answers 503 "Practice exchange
    is catching up", and the gap's start is kept in memory, so nothing can move it. If candles cannot be
    fetched, an `outages` row records the problem and the replay is retried every minute (spec §6: orders
    stay pending, the admin sees an alert).
12. **Settings defaults live in code** (`backend/settings_store.py: DEFAULTS`). Missing keys are inserted at
    startup, so there is no seed migration and only one source for the default values. **Every** settings
    change goes through `service.reconfigure`, which updates the live copy (`service.settings`) and the
    database together. A universe change refuses to drop a symbol that still has OPEN orders, positions or
    holdings. Intraday times change only while the market is closed.
13. **Dev clock:** `DEV_CLOCK_START` (an IST time) runs the backend's clock from that moment at real speed.
    It is allowed only with the fake feed, so the app can be tried outside market hours. Startup refuses a
    clock earlier than the saved state, so use it only against a scratch database, never the real one.
16. **Today's 1-minute chart** (spec §7, §12): `GET /market/{symbol}/candles` serves finished minutes from
    one shared cache, refreshed from the provider at most once a minute per symbol. The browser builds the
    current minute from WebSocket prices, so there are no provider calls per user.
17. **Feed health** (spec §11) reports provider requests in the last minute against the provider's limit
    (300 for Groww in Plan 3, none for the fake feed).
14. **First super admin:** `python -m backend.bootstrap_admin --email … --name …` creates an invite with role
    `super_admin` and prints the link in the owner's own terminal.
15. **Invite accepted** is recorded when the invited user first accepts the disclaimer.

## Review Focus

1. **A DB write fails after the engine already changed.** The engine is rolled back to the last saved
   snapshot and the caller gets 503 "Could not save, try again". → Task 9 `test_save_failure_rolls_engine_back`.
2. **The same order sent twice** (a double tap, or a retry after a lost response, including after the original
   was pruned). One order is created and the retry gets the same order with 200. → Task 9
   `test_concurrent_duplicate_place_creates_one` and `test_duplicate_after_prune_answered_from_db`.
3. **A token from a disabled or deleted user is still valid until it expires.** The profile is checked on
   every request and on WebSocket connect: disabled gives 403, a missing profile gives 403. → Task 4
   `test_disabled_user_403` and `test_missing_profile_403`.
4. **A restart in the middle of a session.** Pending orders that the missed minutes reached fill from
   candles, marked catch_up with the offline note. If candles fail, orders wait. → Task 9
   `test_startup_catch_up_fills_from_candles` and `test_catch_up_failure_blocks_everything`.
5. **A long-open WebSocket outlives its token.** It is closed with 4401 at `exp`. → Task 10
   `test_ws_closes_at_token_expiry`.

---

## File Structure

```
backend/
  settings.py          Settings (pydantic-settings), default_universe()
  clock.py             Clock protocol, SystemClock, OffsetClock, ManualClock, make_clock()
  data/nifty100.txt    default playground universe (one symbol per line)
  exchange/exchange.py + retire_wallet, remove_user, apply_split   (README.md updated)
  market/provider.py   MarketDataProvider protocol, Quote
  market/fake.py       FakeProvider
  auth/tokens.py       TokenVerifier, Claims, InvalidToken
  auth/deps.py         User, ProfileSource, current_user, require_admin
  auth/supabase_admin.py  SupabaseAdmin (generate invite link, delete user), AdminError
  events.py            events_from_changes(), Hub
  db/rows.py           RowSet, rows_from_changes() (pure)
  db/migrate.py        apply_migrations(), CLI
  db/database.py       Database protocol, PoolDatabase, ConnectionDatabase
  db/store.py          SQL reads/writes (save, snapshot, profiles, wallets, audit, ...)
  settings_store.py    DEFAULTS, AppSettings, load_settings(), validators
  service.py           ExchangeService, Refused, SaveFailed
  api/app.py           create_app(AppDeps), /health, CORS
  api/me.py            /me, /me/disclaimer, /wallet, /wallet/reset
  api/orders.py        /orders, /market
  api/ws.py            /ws
  api/admin_users.py   /admin/invites, /admin/users
  api/admin_ops.py     /admin/settings, /admin/feed, /admin/lessons, /admin/corporate-actions, /admin/audit, /admin/outages
  feed.py              FeedLoop
  bootstrap_admin.py   CLI
  main.py              build_app(), uvicorn entry
  README.md            runbook
supabase/migrations/   20261208100000_schema.sql, 20261208100100_rls.sql
tests/backend/         pure tests (no DB)
tests/db/              DB tests (marker `db`), conftest with the rollback connection
.env.example
```

Owner step **before Task 7**: put the connection string of a **separate, empty** Supabase project
(a second free project, used only for tests) in `TEST_DATABASE_URL` in `.env`. The controller stops before
Task 7 if the DB tests skip or the fixture refuses the database.

---

### Task 1: Project setup, settings, clock, default universe

**Files:**
- Modify: `pyproject.toml`
- Create: `uv.lock`, `.env.example`, `backend/settings.py`, `backend/clock.py`, `backend/data/nifty100.txt`
- Test: `tests/backend/test_settings.py`, `tests/backend/test_clock.py`

**Interfaces:**
- Produces: `Settings` with fields `database_url: SecretStr | None`, `test_database_url: SecretStr | None`,
  `supabase_url: str | None`, `supabase_secret_key: SecretStr | None`, `web_origin: str = "http://localhost:3000"`,
  `public_url: str | None = None`, `feed: Literal["fake"] = "fake"`, `dev_clock_start: datetime | None = None`,
  `fake_tick_seconds: float = 2.0`, `ws_auth_timeout: float = 5.0`. Method `require(*fields: str) -> None`.
  `default_universe() -> list[str]`.
- Produces: `Clock` protocol (`now() -> datetime`, IST-aware), `SystemClock()`, `OffsetClock(start)`,
  `ManualClock(start)` with `set(t)` and `advance(seconds)`, `make_clock(settings) -> Clock`.

- [ ] **Step 1: Dependencies.** Set `requires-python = ">=3.14"`. Run
  `uv add fastapi 'uvicorn[standard]' pydantic-settings 'pyjwt[crypto]' 'psycopg[binary,pool]' httpx2` and
  `uv add --dev pytest pytest-asyncio`. In `[tool.pytest.ini_options]` add `asyncio_mode = "auto"`,
  `asyncio_default_fixture_loop_scope = "session"`, `asyncio_default_test_loop_scope = "session"`,
  `addopts = "--tb=short"` and `markers = ["db: needs TEST_DATABASE_URL"]`. Check: `uv run pytest -q -W error` still shows 550 passed.

- [ ] **Step 2: `.env.example`** holds the same keys as the owner's `.env` (DATABASE_URL, TEST_DATABASE_URL,
  SUPABASE_URL, SUPABASE_SECRET_KEY, WEB_ORIGIN, plus commented PUBLIC_URL and DEV_CLOCK_START), with
  placeholder values only. Comments say where each value comes from in Supabase. Never touch `.env` itself.

- [ ] **Step 3: `backend/data/nifty100.txt`**, one symbol per line, in this order:
  `ABB ADANIENSOL ADANIENT ADANIGREEN ADANIPORTS ADANIPOWER AMBUJACEM APOLLOHOSP ASIANPAINT AXISBANK BAJAJ-AUTO BAJAJFINSV BAJAJHLDNG BAJFINANCE BANKBARODA BEL BHARTIARTL BOSCHLTD BPCL BRITANNIA BSE CANBK CGPOWER CHOLAFIN CIPLA COALINDIA CUMMINSIND DIVISLAB DLF DMART DRREDDY EICHERMOT ENRIN ETERNAL GAIL GODREJCP GRASIM HAL HCLTECH HDFCAMC HDFCBANK HDFCLIFE HINDALCO HINDUNILVR HINDZINC HYUNDAI ICICIBANK IDEA INDIGO INFY IOC IRFC ITC JINDALSTEL JIOFIN JSWSTEEL KOTAKBANK LT LTM M&M MARUTI MAXHEALTH MAZDOCK MOTHERSON MUTHOOTFIN NESTLEIND NTPC ONGC PFC PIDILITIND PNB POLYCAB POWERGRID POWERINDIA RELIANCE SBILIFE SBIN SHRIRAMFIN SIEMENS SOLARINDS SUNPHARMA TATACAP TATACONSUM TATAPOWER TATASTEEL TCS TECHM TITAN TMCV TMPV TORNTPHARM TRENT TVSMOTOR ULTRACEMCO UNIONBANK VAML VBL VEDL WIPRO ZYDUSLIFE`
  (source: NSE `ind_nifty100list.csv`, fetched 2026-12-08).

- [ ] **Step 4: Write the failing tests**

```python
# tests/backend/test_settings.py
def test_reads_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pw@h:5432/db")
    s = Settings(_env_file=None)
    assert s.database_url.get_secret_value().endswith("/db")
    assert "pw" not in repr(s) and "pw" not in str(s.model_dump())

def test_require_names_missing_env_vars(monkeypatch):
    for k in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL, SUPABASE_URL"):
        Settings(_env_file=None).require("database_url", "supabase_url")

def test_naive_dev_clock_rejected(monkeypatch):
    monkeypatch.setenv("DEV_CLOCK_START", "2026-12-08T10:00:00")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

def test_default_universe():
    u = default_universe()
    assert len(u) == 100 == len(set(u)) and {"M&M", "BAJAJ-AUTO", "TCS"} <= set(u)
    assert all(s and "|" not in s and s == s.upper() for s in u)

# tests/backend/test_clock.py
def test_manual_clock_advances():
    c = ManualClock(ist("2026-12-08 10:00")); c.advance(90)
    assert c.now() == ist("2026-12-08 10:01") + timedelta(seconds=30)

def test_offset_clock_runs_from_start():
    c = OffsetClock(ist("2026-12-08 10:00"))
    assert timedelta(0) <= c.now() - ist("2026-12-08 10:00") < timedelta(seconds=2)
    assert c.now().utcoffset() == timedelta(hours=5, minutes=30)

def test_make_clock_uses_dev_start(monkeypatch):
    monkeypatch.setenv("DEV_CLOCK_START", "2026-12-08T10:00:00+05:30")
    assert isinstance(make_clock(Settings(_env_file=None)), OffsetClock)
```

(Put the `ist()` helper from `tests/exchange/conftest.py` into a shared `tests/helpers.py`, and import it
from both places.)

- [ ] **Step 5: Run and see them fail** with `uv run pytest tests/backend -q`. Expected: ImportError.
- [ ] **Step 6: Implement.** `Settings` uses `model_config = SettingsConfigDict(env_file=".env", extra="ignore")`.
  A validator rejects a naive `dev_clock_start`. `require()` raises
  `RuntimeError("Missing setting(s) in .env: DATABASE_URL, SUPABASE_URL")`, with names in env-var spelling and
  in argument order. `make_clock` returns `OffsetClock` when `dev_clock_start` is set, otherwise `SystemClock`.
  Every clock returns `datetime` in `engine.core.IST`.
- [ ] **Step 7: Run all tests.** `uv run pytest -q -W error`. Expected: all pass.
- [ ] **Step 8: Commit** with the message `feat(backend): project deps, settings, clocks, default universe`.

---

### Task 2: Engine admin operations

**Files:**
- Modify: `backend/exchange/exchange.py`, `backend/exchange/README.md`
- Test: `tests/exchange/test_admin_ops.py`

**Interfaces:**
- Produces:
  - `Exchange.retire_wallet(wallet_id: str) -> str | None`. Returns None on success: the wallet and all its
    orders are removed from the state. Returns `"Close open orders and positions first"`, and changes nothing,
    if the wallet has an OPEN order, a position or a holding. Raises `ValueError` for an unknown wallet.
  - `Exchange.remove_user(user_id: str) -> int`. Removes every wallet of that user, plus every order,
    position and holding that has that user_id **or** belongs to one of those wallets. Returns how many
    wallets it removed. `order_seq`, ticks and the day sets are untouched.
  - `Exchange.apply_split(symbol: str, num: int, den: int, now: datetime) -> Changes`.
    - Raises `ValueError` for a symbol outside the universe, for `num` or `den` that is not an int (bool
      excluded) between 1 and 1000, or for `num == den`.
    - Refuses with `result=None`, one note and nothing changed. The checks run in this order:
      1. `"The exchange has moved past that date"` (`_before_mark`)
      2. `"Market is open"` (`clock.is_open(now)`)
      3. `f"Close open orders in {symbol} first"`
      4. `f"Intraday positions in {symbol} are still open"`
      5. `"This ratio would leave part shares"`, if any single lot has `lot.qty*num % den != 0`
      6. `"This ratio would make a holding too large"`, if any lot's new qty is above `MAX_QTY`
    - On success, every lot of every holding of the symbol gets `qty = qty*num//den` and
      `price = round(price*den/num, 2)`, and keeps its `charges` and `at`. `last_ticks[symbol].ltp` becomes
      `round_half_tick(ltp*den/num)`. Returns
      `Changes(holdings=[...], notes=[f"Applied {num}:{den} to {symbol} for {n} holdings"])`.
  - `Trade` gets a new field `opened_at: datetime`, the `at` of the FIFO lot the trade closes, set where
    `_fill_sell` builds each Trade. Trades are not in the saved state, so `serialize.py` does not change.
- None of the three calls advance the date mark or close days.

- [ ] **Step 1: Write the failing tests**

```python
def test_retire_wallet_removes_wallet_and_finished_orders(ex_with_filled_and_sold): ...
    assert ex.retire_wallet("w1") is None
    assert "w1" not in ex.state.wallets and not [o for o in ex.state.orders.values() if o.wallet_id == "w1"]
    state_from_dict(state_to_dict(ex.state))  # still loads

@pytest.mark.parametrize("held", ["open_order", "position", "holding"])
def test_retire_wallet_refused_while_active(held, ...):
    assert ex.retire_wallet("w1") == "Close open orders and positions first"
    assert before == state_to_dict(ex.state)

def test_retire_unknown_wallet_raises(ex): pytest.raises(ValueError, ex.retire_wallet, "nope")

def test_remove_user_removes_only_that_user(...):  # u1 has open order + MIS position + holding; u2 has a wallet
    seq = ex.state.order_seq
    assert ex.remove_user("u1") == 1
    assert {w.user_id for w in ex.state.wallets.values()} == {"u2"}
    assert all(o.user_id == "u2" for o in ex.state.orders.values())
    assert not ex.state.positions and ex.state.order_seq == seq
    state_from_dict(state_to_dict(ex.state))

def test_split_two_for_one(...):  # holding 10 @ 100.00, charges 1.20, after 15:30
    ch = ex.apply_split("TCS", 2, 1, ist("2026-12-08 16:00"))
    lot = ex.state.holdings[("w1", "TCS")].lots[0]
    assert (lot.qty, lot.price, lot.charges) == (20, 50.0, 1.2)
    assert ch.holdings and ch.result is None and ch.notes == ["Applied 2:1 to TCS for 1 holdings"]

def test_split_scales_last_tick(...): assert ex.state.last_ticks["TCS"].ltp == 50.05  # from 100.10

@pytest.mark.parametrize("case,note", [
    ("market_open", "Market is open"),
    ("open_order", "Close open orders in TCS first"),
    ("mis_position", "Intraday positions in TCS are still open"),
    ("part_shares", "This ratio would leave part shares"),     # one lot of 3 shares, ratio 3:2
    ("part_lots", "This ratio would leave part shares"),       # lots [1, 1], ratio 3:2 (holding total is whole)
    ("too_large", "This ratio would make a holding too large"),  # lot of 2,000,000, ratio 10:1
])
def test_split_refused(case, note, ...):
    assert ch.notes == [note] and before == state_to_dict(ex.state)

def test_state_loads_after_split(...): state_from_dict(state_to_dict(ex.state))

def test_split_bad_args_raise(ex):
    for args in (("XYZ", 2, 1), ("TCS", 0, 1), ("TCS", 2, 2), ("TCS", 2.0, 1), ("TCS", 1001, 1), ("TCS", True, 1)):
        with pytest.raises(ValueError): ex.apply_split(*args, ist("2026-12-08 16:00"))

def test_remove_user_also_drops_foreign_orders_on_their_wallet(...): ...  # u2's REJECTED "Not your wallet" order on w1
def test_trade_has_opened_at(...): assert trade.opened_at == lot_buy_fill_time
```

- [ ] **Step 2: Run and see them fail** with `uv run pytest tests/exchange/test_admin_ops.py -q`.
- [ ] **Step 3: Implement** the three methods. All checks run before any change, so a refusal changes
  nothing. Add a "Host operations" paragraph to `README.md` describing the three calls and when the host
  uses them (reset, delete user, admin split/bonus).
- [ ] **Step 4: Run all tests.** `uv run pytest -q -W error`.
- [ ] **Step 5: Commit** with the message `feat(exchange): retire_wallet, remove_user, apply_split for the host`.

---

### Task 3: Market data provider and fake feed

**Files:**
- Create: `backend/market/__init__.py`, `backend/market/provider.py`, `backend/market/fake.py`
- Test: `tests/backend/test_fake_provider.py`, `tests/backend/test_provider_safety.py`

**Interfaces:**
- Produces: `Quote` (frozen dataclass: symbol, ltp, open, high, low, prev_close, at).
  `MarketDataProvider(Protocol)` with
  `async get_ltp(symbols: list[str]) -> dict[str, float]`, `async get_quote(symbol: str) -> Quote` and
  `async get_intraday_candles(symbol: str, day: date, interval_minutes: int = 1) -> list[Bar]`
  (`engine.core.Bar`, `t` IST-aware at the minute start).
- Produces: `FakeProvider(clock: Clock, seed: int = 0)`.
- The price path is deterministic per (seed, symbol, day). The base price is
  `round_half_tick(100 + zlib.crc32(symbol.encode()) % 4900)`. There is one random step per second of the
  session (09:15:00–15:29:59, 22,500 steps) drawn from `random.Random(f"{seed}|{symbol}|{day}")` as
  `gauss(0, 0.0002)` relative moves. Prices are rounded to ₹0.05 and floored at ₹0.05.
- `ltp` at time t is the path value at that second. Before 09:15 it is the day's open. After 15:30, and on a
  non-trading day, it is the last trading day's close.
- A minute candle is the o/h/l/c of that minute's 60 seconds, with v=0. For today,
  `get_intraday_candles` returns only minutes that ended at or before `clock.now()`.
- It caches the path per (symbol, day) for at most 2 days.

- [ ] **Step 1: Write the failing tests**

```python
async def test_deterministic_and_on_tick():
    a, b = FakeProvider(ManualClock(ist("2026-12-08 10:00"))), FakeProvider(ManualClock(ist("2026-12-08 10:00")))
    pa, pb = await a.get_ltp(["TCS", "INFY"]), await b.get_ltp(["TCS", "INFY"])
    assert pa == pb and pa["TCS"] != pa["INFY"]
    assert all(p > 0 and on_tick(p) for p in pa.values())

async def test_candles_consistent_and_only_finished_minutes():
    p = FakeProvider(ManualClock(ist("2026-12-08 10:00") + timedelta(seconds=30)))
    bars = await p.get_intraday_candles("TCS", date(2026, 12, 8))
    assert len(bars) == 45 and bars[0].t == ist("2026-12-08 09:15") and bars[-1].t == ist("2026-12-08 09:59")
    assert all(b.l <= min(b.o, b.c) <= max(b.o, b.c) <= b.h for b in bars)

async def test_ltp_matches_candle_open(): ...  # ltp at 09:30:00 == bar(09:30).o

async def test_after_close_is_day_close(): ...  # ltp at 16:00 == last bar's c

async def test_quote_fields(): q = await p.get_quote("TCS"); assert q.low <= q.ltp <= q.high

# tests/backend/test_provider_safety.py  (spec §15)
FORBIDDEN = re.compile(r"order|place|cancel|modify|trade|position|portfolio|holding|margin|fund|basket|gtt", re.I)
@pytest.mark.parametrize("cls", [MarketDataProvider, FakeProvider])
def test_provider_exposes_prices_only(cls):
    public = {n for n in dir(cls) if not n.startswith("_")}
    assert public == {"get_ltp", "get_quote", "get_intraday_candles"}
    assert not [n for n in public if FORBIDDEN.search(n)]
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Use `SessionClock` from `engine.calendar` with `load_holidays()` to find trading
  days.
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(market): price-only provider interface and deterministic fake feed`.

---

### Task 4: Login token verification and auth dependencies

**Files:**
- Create: `backend/auth/__init__.py`, `backend/auth/tokens.py`, `backend/auth/deps.py`
- Test: `tests/backend/test_tokens.py`, `tests/backend/test_auth_deps.py`, `tests/backend/conftest.py`
  (fixtures and helpers `ec_key`, `fetch_counter` (wraps the JWKS dict, counts `.calls`), `verifier` (built
  on `fetch_counter`), `make_token(sub, **claims)`, `token_with_kid(kid)`, `good_claims`, `unsigned_token(claims)`)

**Interfaces:**
- Produces: `Claims` (frozen: `sub: str`, `exp: datetime`, `email: str | None`), `InvalidToken(Exception)`.
- Produces: `TokenVerifier(supabase_url: str, fetch_jwks: Callable[[], dict] | None = None)`. The default
  `fetch_jwks` GETs `f"{supabase_url}/auth/v1/.well-known/jwks.json"` with a 5 s timeout.
  `verify(token: str) -> Claims` is sync and works like this:
  1. Read `jwt.get_unverified_header(token)`. Reject the token unless `alg` is `ES256` or `RS256` and `kid`
     is a non-empty str.
  2. Find the key by `kid` in the cached key set (`jwt.PyJWKSet`). On a miss, refetch at most once per 60 s,
     under a `threading.Lock`; otherwise reject without any network call. Cache the set for 300 s.
  3. Decode with that `PyJWK` and `algorithms=[jwk.algorithm_name]`, so the header's alg must match the key
     type. Use `audience="authenticated"`, `issuer=f"{supabase_url}/auth/v1"`, and require `exp`, `sub`,
     `aud` and `iss`.
  4. Require `role == "authenticated"` and `is_anonymous` not true.
  5. Turn any exception into `InvalidToken`, whose message never contains the token.
- Produces: `User` (frozen: `id, email, name, role, disabled, disclaimer_accepted_at`).
  `ProfileSource(Protocol)` with `async get(user_id: str) -> User | None`.
  `async current_user(request: Request) -> User` reads `request.app.state.verifier` and
  `request.app.state.profiles`, and runs `verify` in a worker thread (`anyio.to_thread.run_sync`).
  `async require_admin(user = Depends(current_user)) -> User`.
- Errors (FastAPI `HTTPException`): 401 `"Not signed in"` for a missing, invalid or expired token, with header
  `WWW-Authenticate: Bearer`; 403 `"Account not set up"` when there is no profile; 403 `"Account disabled"`;
  403 `"Admins only"`.

- [ ] **Step 1: Write the failing tests.** The verifier tests pass a `fetch_jwks` that returns the public
  half of a locally generated P-256 key as a JWKS dict, and count its calls. No network.

```python
def test_valid_token(verifier, make_token):
    c = verifier.verify(make_token("11111111-1111-1111-1111-111111111111"))
    assert c.sub == "11111111-1111-1111-1111-111111111111"

@pytest.mark.parametrize("bad", [
    {"exp": -60}, {"aud": "anon"}, {"iss": "https://evil/auth/v1"}, {"role": "anon"}, {"sub": None},
])
def test_rejected_claims(verifier, make_token, bad):
    with pytest.raises(InvalidToken): verifier.verify(make_token("u", **bad))

def test_hs256_and_none_refused(verifier):
    for tok in (jwt.encode(good_claims, "secret", algorithm="HS256"), unsigned_token(good_claims)):
        with pytest.raises(InvalidToken): verifier.verify(tok)

def test_rs256_header_with_ec_key_is_invalid_not_crash(verifier, ...): ...  # InvalidToken, not TypeError
def test_unknown_kid_refetches_at_most_once_a_minute(verifier, fetch_counter):
    for _ in range(20):
        with pytest.raises(InvalidToken): verifier.verify(token_with_kid("unknown"))
    assert fetch_counter.calls <= 2   # initial load + one refetch
def test_missing_kid_never_fetches(verifier, fetch_counter): ...
def test_anonymous_user_refused(verifier, make_token): ...  # is_anonymous=True
def test_token_not_in_error(verifier):
    tok = "x.y.z-secret"; e = pytest.raises(InvalidToken, verifier.verify, tok).value
    assert tok not in str(e)

# test_auth_deps.py: a tiny FastAPI app with GET /who (current_user) and GET /admin (require_admin)
def test_no_header_401(client): r = client.get("/who"); assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
def test_disabled_user_403(client, token_for): assert client.get("/who", headers=token_for("disabled")).json()["detail"] == "Account disabled"
def test_missing_profile_403(client, token_for): assert client.get("/who", headers=token_for("ghost")).json()["detail"] == "Account not set up"
def test_learner_not_admin(client, token_for): assert client.get("/admin", headers=token_for("learner")).status_code == 403
def test_admin_ok(client, token_for): assert client.get("/admin", headers=token_for("admin")).status_code == 200
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Never put the token in an exception message or a log line.
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(auth): verify Supabase tokens via JWKS; current_user and require_admin`.

---

### Task 5: Events and the WebSocket hub

**Files:**
- Create: `backend/events.py`
- Test: `tests/backend/test_events.py`

**Interfaces:**
- Consumes: `Changes`, `ExchangeState` (Plan 1); `catchup.NOTE`.
- Produces: `events_from_changes(changes: Changes, state: ExchangeState) -> dict[str, list[dict]]`. It is pure
  and JSON-safe: Decimal-free floats, ISO datetimes, enum values as strings. It groups events by user_id.
  Message shapes:
  - `{"type": "order", "order": {...order fields...}}`
  - `{"type": "fill", "fill": {...}, "note": NOTE}`, where `note` is present only when `source == "catch_up"`
  - `{"type": "wallet", "wallet": {id, cash, blocked_cash, free_cash}}`
  - `{"type": "position" | "holding", "wallet_id", "symbol", "qty", "avg_price"}`, with qty 0 when the key is
    gone from the state
  - `{"type": "trade", "trade": {...}}`
- Produces: `Hub()` with `connect(user_id: str, send: Callable[[dict], Awaitable[None]]) -> Subscription`,
  `disconnect(sub)`, `watch(sub, symbols: list[str]) -> None`, `async publish_user_events(events: dict[str,
  list[dict]])`, `async publish_price(symbol: str, ltp: float, at: datetime)`, which sends
  `{"type": "price", "symbol", "ltp", "at"}` to every subscription watching the symbol, and
  `async disconnect_user(user_id: str, code: int, reason: str)`. `Subscription` has `.close(code, reason)`
  set by the WebSocket route. A failing `send` drops that subscription and never raises.

- [ ] **Step 1: Write the failing tests**

```python
def test_events_grouped_by_user(): ...  # Changes with u1 order+fill+wallet and u2 wallet
    ev = events_from_changes(ch, ex.state)
    assert set(ev) == {"u1", "u2"} and [e["type"] for e in ev["u1"]] == ["order", "fill", "wallet"]
    json.dumps(ev)  # JSON-safe

def test_catch_up_fill_has_note(): assert ev["u1"][i]["note"] == "Filled while the practice exchange was offline, using minute prices."
def test_emptied_position_reports_qty_zero(): ...

async def test_hub_routes_prices_to_watchers_only():
    hub, a, b = Hub(), Inbox(), Inbox()
    sa, sb = hub.connect("u1", a.send), hub.connect("u2", b.send)
    hub.watch(sa, ["TCS"]); await hub.publish_price("TCS", 3900.0, ist("2026-12-08 10:00"))
    assert a.msgs[0]["type"] == "price" and b.msgs == []

async def test_hub_user_events_only_to_that_user(): ...
async def test_failing_send_is_dropped(): ...  # send raises -> later publishes don't call it
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(backend): per-user events from engine Changes and the WebSocket hub`.

---

### Task 6: Turning engine Changes into rows

**Files:**
- Create: `backend/db/__init__.py`, `backend/db/rows.py`
- Test: `tests/backend/test_rows.py`

**Interfaces:**
- Produces: `RowSet` dataclass with `orders, fills, wallets, trades, positions_upsert, holdings_upsert:
  list[dict]` and `positions_delete, holdings_delete: list[tuple[str, str]]` (wallet_id, symbol).
  `rows_from_changes(changes: Changes, state: ExchangeState) -> RowSet`.
- Row dict keys match the Task 7 column names exactly. `order_row` has id, client_order_id, user_id,
  wallet_id, symbol, side, product, type, qty, limit_price, trigger_price, status, reject_reason, triggered,
  blocked_cash, square_off, seq, placed_at and updated_at. Enums become their `.value`, and None stays None.
  `fill_row` has id, order_id, user_id, wallet_id, symbol, side, product, qty, price, ltp_at_fill (from
  `fill.ltp`), charges (the dict), source and filled_at (from `fill.at`). `wallet_row` has id, user_id,
  start_amount, cash and blocked_cash. `trade_row` has id, user_id, wallet_id, symbol, product, qty,
  buy_price, sell_price, buy_charges, sell_charges, charges
  (`{"buy": b, "sell": s, "total": round(b + s, 2)}`), gross, net, sell_fill_id, opened_at and closed_at.
  The book row
  has wallet_id, user_id, symbol, qty and avg_price (`round(avg_price, 4)`).
- **Delete or upsert is decided from `state`, not from the Changes item**: if the key is missing from
  `state.positions` or `state.holdings`, it goes in the delete list; otherwise the row is built from the
  state's object.

- [ ] **Step 1: Write the failing tests**

```python
def test_emptied_position_is_deleted(): ...      # sell all MIS -> positions_delete == [("w1","TCS")]
def test_reopened_in_same_call_upserts_from_state(): ...  # Changes item qty 0 but state has new lots -> upsert with state qty
def test_trade_charges_json(): assert rs.trades[0]["charges"] == {"buy": 1.2, "sell": 3.4, "total": 4.6}
def test_rejected_order_row_keeps_nulls(): assert row["symbol"] is None and row["qty"] == 0 and row["status"] == "REJECTED"
def test_fill_row_fields(): assert row["source"] == "catch_up" and row["charges"]["total"] == fill.charges["total"]
def test_rows_are_plain_values(): json.dumps(rows, default=str)  # no enums or dataclasses left
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(db): map engine Changes to table rows`.

---

### Task 7: Schema, row-level security, migration runner

**Before starting:** `TEST_DATABASE_URL` in `.env` must reach a Supabase Postgres (the owner's step). Check
with `uv run python -c "import psycopg,os;from backend.settings import Settings;psycopg.connect(Settings().test_database_url.get_secret_value()).close()"`.

**Files:**
- Create: `supabase/migrations/20261208100000_schema.sql`, `supabase/migrations/20261208100100_rls.sql`,
  `backend/db/migrate.py`
- Test: `tests/db/conftest.py`, `tests/db/test_migrate.py`, `tests/db/test_rls.py`

**Interfaces:**
- Produces: `async apply_migrations(conn: psycopg.AsyncConnection, directory: Path = MIGRATIONS_DIR) -> list[str]`.
  It runs files in name order, each inside `conn.transaction()` (a savepoint when the caller already has a
  transaction open). Its bootstrap creates `private` (`revoke all on schema private from public, anon,
  authenticated`) and `private.schema_migrations`. It records `(version, sha256)` there, skips applied
  versions, and
  raises `RuntimeError(f"Migration {version} was changed after it was applied")` when a checksum differs.
  It takes `pg_advisory_xact_lock(81_726_354)` first. CLI: `uv run python -m backend.db.migrate` connects
  with `DATABASE_URL` in autocommit mode (so each file commits on its own) and prints the applied versions.
- Produces fixtures in `tests/db/conftest.py`:
  - every test in `tests/db` gets the `db` marker
  - "missing" means `Settings(_env_file=REPO_ROOT / ".env").test_database_url is None`; then the tests are
    skipped with the reason `"TEST_DATABASE_URL not set"`
  - session fixture `db_conn`, an `AsyncConnection`:
    - **fails** (does not skip) if TEST_DATABASE_URL equals DATABASE_URL
    - connect errors are re-raised as
      `RuntimeError(f"Could not connect to TEST_DATABASE_URL: {type(e).__name__}") from None`
    - runs `set lock_timeout = '5s'`
    - opens an outer transaction and applies migrations inside it, then **fails** with
      `"TEST_DATABASE_URL points at a database in use"` if `exchange_state`, `profiles` or `settings` already
      has rows
    - always rolled back at the end
  - function fixture `conn`: `async with db_conn.transaction(force_rollback=True)`, yielding `db_conn`
  - `async make_user(conn, email, role="learner", name="Test") -> str` inserts `auth.users` (instance_id
    `00000000-0000-0000-0000-000000000000`, id, aud and role `authenticated`, email, created_at, updated_at)
    and a `profiles` row
  - `as_role(conn, role, uid=None)`, an async context manager that opens its own savepoint and needs no
    reset step (rolling the savepoint back undoes `SET LOCAL` even when the transaction aborted):
    `async with conn.transaction(force_rollback=True): await conn.execute(sql.SQL("set local role
    {}").format(sql.Identifier(role))); await conn.execute("select set_config('request.jwt.claims', %s,
    true)", [claims_json]); yield`
  - **Rule for every statement expected to fail** (InsufficientPrivilege, RLS violation, UniqueViolation,
    FK error): `with pytest.raises(X): async with conn.transaction(): await conn.execute(...)`. The inner
    savepoint rolls back, so later statements in the same test still work.
- Tables (`public` schema; money columns `numeric(14,2)`, prices `numeric(12,2)`, avg prices
  `numeric(14,4)`; every `user_id uuid not null references auth.users(id) on delete cascade`):
  - `profiles(id uuid pk references auth.users on delete cascade, name text not null, email text, role text not null default 'learner' check (role in ('super_admin','learner')), disabled bool not null default false, created_by uuid references auth.users on delete set null, disclaimer_accepted_at timestamptz, created_at timestamptz not null default now())`
  - `invites(id uuid pk default gen_random_uuid(), email text not null, name text not null, role text not null default 'learner', user_id uuid references auth.users on delete cascade, created_by uuid references auth.users on delete set null, created_at timestamptz not null default now(), expires_at timestamptz not null, accepted_at timestamptz, revoked bool not null default false)`, plus a unique index on `lower(email)` where not revoked and accepted_at is null
  - `wallets(id uuid pk, user_id, start_amount, cash, blocked_cash, active bool not null default true, created_at timestamptz not null default now(), archived_at timestamptz)`, plus a unique index on `(user_id)` where active
  - `orders(id uuid pk, client_order_id text not null, user_id, wallet_id uuid not null references wallets on delete cascade, symbol text, side text check (side in ('BUY','SELL')), product text check (product in ('MIS','CNC')), type text check (type in ('MARKET','LIMIT','SL','SL-M')), qty int not null check (qty >= 0), limit_price, trigger_price, status text not null check (status in ('OPEN','FILLED','CANCELLED','REJECTED')), reject_reason text, triggered bool not null, blocked_cash, square_off bool not null, seq bigint not null, placed_at timestamptz not null, updated_at timestamptz not null)`, plus `create unique index orders_user_client_uniq on orders(user_id, client_order_id) where not square_off`
  - `fills(id uuid pk, order_id uuid not null references orders on delete cascade, user_id, wallet_id uuid not null references wallets on delete cascade, symbol text not null, side, product, qty int not null check (qty > 0), price, ltp_at_fill, charges jsonb not null, source text not null check (source in ('live','catch_up')), filled_at timestamptz not null)`
  - `positions` and `holdings`: `(wallet_id uuid references wallets on delete cascade, user_id, symbol text, qty int not null check (qty > 0), avg_price, updated_at timestamptz not null default now(), primary key (wallet_id, symbol))`
  - `trades(id uuid pk, user_id, wallet_id references wallets on delete cascade, symbol, product, qty, buy_price, sell_price, buy_charges, sell_charges, charges jsonb, gross, net, sell_fill_id uuid not null references fills on delete cascade, opened_at timestamptz not null, closed_at timestamptz not null)`
  - `lesson_progress(user_id, lesson_slug text check (lesson_slug ~ '^[a-z0-9-]{1,80}$'), status text not null check (status in ('not_started','in_progress','done')), quiz_score numeric(5,2), updated_at timestamptz not null default now(), primary key (user_id, lesson_slug))`
  - `stock_days(symbol text, day date, storage_path text not null, bars int not null, saved_at timestamptz not null default now(), primary key (symbol, day))`
  - `settings(key text pk, value jsonb not null, updated_by uuid references auth.users on delete set null, updated_at timestamptz not null default now())`
  - `lesson_status(lesson_slug text pk check (lesson_slug ~ '^[a-z0-9-]{1,80}$'), status text not null check (status in ('draft','reviewed')), changed_by uuid references auth.users on delete set null, changed_at timestamptz not null default now())`
  - `corporate_actions(id bigint generated always as identity pk, symbol text not null, kind text not null check (kind in ('split','bonus')), ratio_num int not null, ratio_den int not null, ex_date date not null, applied_by uuid references auth.users on delete set null, applied_at timestamptz not null default now())`
  - `audit_log(id bigint generated always as identity pk, actor uuid references auth.users on delete set null, action text not null, target text, details jsonb not null default '{}', at timestamptz not null default now())`
  - `outages(id bigint generated always as identity pk, started_at timestamptz not null, ended_at timestamptz not null, symbols text[] not null default '{}', caught_up_at timestamptz, problems text)`
  - `exchange_state(id int pk check (id = 1), version int not null, state jsonb not null, saved_at timestamptz not null)`
  - `backend_endpoint(id int pk check (id = 1), url text not null, updated_at timestamptz not null default now())`
  - indexes: `orders(user_id, placed_at desc)`, `fills(user_id, filled_at desc)`, `trades(user_id, closed_at desc)`
- RLS migration:
  - `alter table … enable row level security` on every table above
  - `revoke all on all tables in schema public from anon`
  - `revoke insert, update, delete, truncate on all tables in schema public from authenticated`, then
    `grant insert, update on lesson_progress to authenticated`
  - `revoke select on invites, corporate_actions, audit_log, outages, exchange_state from authenticated`
  - so tables created by later migrations start locked:
    `alter default privileges in schema public revoke all on tables from anon` and
    `alter default privileges in schema public revoke insert, update, delete, truncate on tables from authenticated`
  - `to authenticated` select policies: profiles `id = (select auth.uid())`; wallets, orders, fills,
    positions, holdings and trades `user_id = (select auth.uid())`; lesson_progress select, insert and update
    with `user_id = (select auth.uid())` (using and with check); stock_days, settings, lesson_status and
    backend_endpoint `using (true)`
  - no policies on invites, corporate_actions, audit_log, outages or exchange_state

- [ ] **Step 1: Write the failing tests**

```python
async def test_apply_is_idempotent(conn): assert await apply_migrations(conn) == []   # db_conn already applied all
async def test_changed_migration_refused(conn, tmp_path): ...  # copy dir, record, edit a file -> RuntimeError match "was changed"

async def test_learner_reads_only_own_rows(conn):
    a, b = await make_user(conn, "a@x.test"), await make_user(conn, "b@x.test")
    await seed_wallet_order_fill_position_holding_trade(conn, a); await seed_...(conn, b)
    async with as_role(conn, "authenticated", a):
        for t in ("wallets", "orders", "fills", "positions", "holdings", "trades"):
            rows = await (await conn.execute(f"select user_id from {t}")).fetchall()
            assert rows and {str(r[0]) for r in rows} == {a}
        assert [str(r[0]) for r in await (await conn.execute("select id from profiles")).fetchall()] == [a]

@pytest.mark.parametrize("sql", ["insert into wallets(id,user_id,start_amount,cash,blocked_cash) values (gen_random_uuid(), auth.uid(), 1,1,0)",
                                 "update orders set status='FILLED'", "delete from fills"])
async def test_learner_cannot_write_money_tables(conn, sql):
    async with as_role(conn, "authenticated", a):
        with pytest.raises(psycopg.errors.InsufficientPrivilege): await conn.execute(sql)

async def test_lesson_progress_own_rows_only(conn): ...   # own upsert ok; other user_id -> RLS violation
@pytest.mark.parametrize("t", ["exchange_state", "invites", "audit_log", "outages", "corporate_actions"])
async def test_learner_cannot_read_service_tables(conn, t): ...  # InsufficientPrivilege
async def test_migrations_table_not_exposed(conn): ...  # as authenticated: select from private.schema_migrations -> InsufficientPrivilege
async def test_anon_reads_nothing(conn): ...   # select from orders as anon -> InsufficientPrivilege
async def test_settings_and_endpoint_readable(conn): ...
async def test_client_order_id_unique_per_user(conn): ...  # same id twice for a -> UniqueViolation; same id for b ok
async def test_square_off_id_may_repeat_a_user_id(conn): ...  # REJECTED user row "squareoff-X" + square_off row same user/id -> both saved
async def test_bad_lesson_slug_refused(conn): ...  # own row with slug "Bad Slug!" -> CheckViolation
async def test_one_active_wallet_per_user(conn): ...
async def test_deleting_auth_user_cascades(conn): ...   # delete from auth.users -> no rows left in any user table
```

- [ ] **Step 2: Run and see them fail.** Expected: errors for the missing tables, and **0 skipped**.
- [ ] **Step 3: Implement** the two migrations and the runner.
- [ ] **Step 4: Run all tests.** `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(db): Supabase schema, row-level security, migration runner`.

---

### Task 8: Database access, store, settings store

**Files:**
- Create: `backend/db/database.py`, `backend/db/store.py`, `backend/settings_store.py`
- Test: `tests/db/test_store.py`, `tests/backend/test_settings_store.py`

**Interfaces:**
- Produces: `Database(Protocol)` with `transaction() -> AsyncContextManager[AsyncConnection]` and
  `connection() -> AsyncContextManager[AsyncConnection]` (reads, no transaction block).
  - `PoolDatabase(url: str)` wraps an `AsyncConnectionPool` (min 1, max 4) and has `async open()` and
    `async close()`. `open()` re-raises connect errors as
    `RuntimeError(f"Could not connect to DATABASE_URL: {type(e).__name__}") from None`.
  - `ConnectionDatabase(conn)` is the test version: `transaction()` yields `conn` inside `conn.transaction()`
    (a savepoint), and `connection()` yields `conn`.
- Produces in `store.py` (all `async`, first argument `conn`; uuids are passed and returned as `str`):
  - `save(conn, rows: RowSet, snapshot: dict, saved_at: datetime) -> None`. It upserts orders and wallets,
    inserts fills and then trades, upserts and deletes positions and holdings, and upserts
    `exchange_state(1, snapshot["version"], snapshot, saved_at)`. A new wallet row is inserted with
    `active=true`; an upsert never changes `active` or `archived_at`. Only one active wallet per user is
    allowed, so a caller replacing a wallet archives the old one in the same transaction **before** `save`.
  - `load_snapshot(conn) -> tuple[dict, datetime] | None`
  - `find_order(conn, user_id, client_order_id) -> dict | None`, which returns order columns as a dict and
    filters `and not square_off`
  - `get_order(conn, order_id) -> dict | None`
  - `get_profile(conn, user_id) -> User | None`
  - `set_disclaimer(conn, user_id, at)`, which also sets `invites.accepted_at` where `user_id` matches and it
    is null
  - `active_wallet(conn, user_id) -> dict | None`, `reset_count(conn, user_id) -> int` (count of archived
    wallets), `archive_wallet(conn, wallet_id, at)`, `deactivate_user(conn, user_id, at)` (profile disabled,
    every active wallet archived)
  - `save_setting(conn, key, value, actor, at)`
  - `record_corporate_action(conn, symbol, kind, num, den, ex_date, actor, at)`
  - `audit(conn, actor, action, target, details: dict)`
  - `record_outage(conn, started_at, ended_at, symbols, caught_up_at, problems)`
  - `set_endpoint(conn, url, at)`
  - `PgProfiles(db: Database)`, the `ProfileSource` from Task 4 over `get_profile`
- Produces in `settings_store.py`: `DEFAULTS: dict` with keys `universe` (= `default_universe()`),
  `wallet_limits` (`{"min": 10000, "max": 10000000, "presets": [50000, 100000, 500000, 1000000]}`),
  `charges` (`{"intraday": asdict(INTRADAY), "delivery": asdict(DELIVERY)}`), `mis_times`
  (`{"entry_cutoff": "15:00", "squareoff": "15:10"}`), `feed_enabled` (true) and `invite_days` (7).
  - `AppSettings` (frozen dataclass of the parsed values) with `exchange_config() -> ExchangeConfig` and
    `session_clock(holidays) -> SessionClock`
  - `async load_settings(conn) -> AppSettings` inserts any missing DEFAULTS keys
    (`on conflict do nothing`), then reads them
  - `validate(key: str, value) -> object` returns the cleaned value or raises `ValueError` with the message
    shown to the admin. Rules: universe is 1–1000 unique valid symbols; wallet_limits has
    1 ≤ min ≤ max ≤ 1_000_000_000 and every preset within; charges has every field a number ≥ 0 and every
    `_pct` ≤ 100; mis_times has 09:15 < entry_cutoff ≤ squareoff < 15:30 in "HH:MM"; feed_enabled is a bool;
    invite_days is an int 1–30. An unknown key is a ValueError.

- [ ] **Step 1: Write the failing tests**

```python
async def test_save_and_load_snapshot(conn): ...   # save RowSet from open_wallet+place; load_snapshot == (snapshot, saved_at)
async def test_save_upserts_status_change(conn): ... # place then cancel -> one orders row, status CANCELLED
async def test_save_deletes_emptied_position(conn): ...
async def test_save_is_atomic(conn): ...           # inside `with pytest.raises(...): async with conn.transaction():` save a RowSet with a fill whose order_id is unknown; afterwards no order/wallet/snapshot row exists
async def test_archive_then_save_new_wallet(conn): ...  # one transaction: archive_wallet(old) then save(new wallet) succeeds under the one-active index
async def test_find_order_by_client_id(conn): ...
async def test_set_disclaimer_marks_invite_accepted(conn): ...
async def test_load_settings_inserts_defaults_once(conn): ...  # second call doesn't overwrite an edited key

def test_validate_mis_times(): pytest.raises(ValueError, validate, "mis_times", {"entry_cutoff": "15:20", "squareoff": "15:10"})
def test_validate_wallet_limits(): ...
def test_app_settings_builds_engine_config(): s.exchange_config().universe == frozenset(DEFAULTS["universe"])
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Write SQL with psycopg parameters (`%s` or `%(name)s`). Never build SQL text from
  values. Jsonb values use `psycopg.types.json.Jsonb`.
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(db): database access, store, settings with defaults`.

---

### Task 9: ExchangeService

**Files:**
- Create: `backend/service.py`
- Modify: `tests/db/conftest.py` (shared service test helpers, below)
- Test: `tests/db/test_service.py`

**Interfaces:**
- Consumes: Tasks 2, 3, 5, 6, 8.
- Produces: `Refused(Exception)` with `status: int` and `detail: str`, and `SaveFailed(Refused)`
  (status 503, detail `"Could not save, try again"`).
- Produces: `ExchangeService(db: Database, clock: Clock, provider: MarketDataProvider, hub: Hub,
  holidays: dict[str, str] | None = None)`.
- **Two clocks, two names.** `self.clock: Clock` (Task 1) gives "now". `self.session: SessionClock` is built
  in `start()` with `self.settings.session_clock(holidays or load_holidays())`. The engine is always
  `Exchange(self.settings.exchange_config(), self.session, new_id, state)`, with
  `new_id = lambda prefix: str(uuid.uuid4())`. Read-only properties: `settings: AppSettings`,
  `exchange: Exchange`, `session: SessionClock`, `clock: Clock`, `catching_up: bool`,
  `live_from: datetime | None`.
- **One lock for the whole sequence.** Every method that changes the engine or saves holds `self._lock`, one
  `asyncio.Lock`, across all of these steps:
  1. the engine call
  2. building the rows, events and snapshot
  3. one `db.transaction()`, in which `before` writes run, then `store.save(conn, rows, snapshot,
     clock.now())`, then `after` writes. `before` and `after` are lists of `async (conn) -> None`; for
     example reset passes `archive_wallet` in `before` and the audit row in `after`.
  4. on success, `self._last_saved = snapshot`
  5. on failure, rebuild with `Exchange(cfg, self.session, new_id, state_from_dict(self._last_saved))`,
     restore any settings or session times changed for this call, and raise `SaveFailed`

  Only publishing to the hub happens after the lock is released. For `on_tick` the price is published
  first, then the user events.
- **Engine `ValueError`:** reload the same way, log the message (one line), and raise
  `Refused(500, "Internal error")`.
- **While `catching_up`**, every one of these raises `Refused(503, "Practice exchange is catching up")` and
  saves nothing: `open_wallet`, `reset_wallet`, `place`, `modify`, `cancel`, `on_tick`, `on_time`,
  `save_if_dirty`, `prune`, `apply_split`, `remove_user` and `reconfigure`.
- Methods:
  - `async start() -> None`:
    1. Load settings (Task 8) and the snapshot, or start empty.
    2. Refuse to start (`RuntimeError("The clock is before the saved exchange state …")`) if `clock.now()`
       is earlier than the snapshot's `saved_at`, or its date is earlier than `state.latest_day`.
    3. Build the engine and set `self._gap_start = saved_at` (kept in memory, never re-read).
    4. Set `live_from = B` (`clock.now()` floored to the minute, plus 1 minute) and `catching_up = True`.
    5. Call `retry_catch_up()` once.
    6. With no snapshot (first ever start), there is nothing to catch up: set `live_from = clock.now()` and
       `catching_up = False`, then save the empty snapshot through the internal save (not the guarded
       methods).
  - `async retry_catch_up() -> bool`: if `clock.now() < live_from + 5 s`, return False without doing
    anything. Otherwise:
    1. The symbols are every symbol with an OPEN order or an MIS position (any day).
    2. The bars come from `provider.get_intraday_candles` for each trading day from `_gap_start.date()` to
       `live_from.date()`.
    3. Run `ex.catch_up_many(bars, _gap_start, live_from)` and save.
    4. If the gap overlapped a session, write an outages row (`caught_up_at = now`).
    5. Set `catching_up = False` and return True.

    If the provider raises, write one outages row with `problems = f"{type(e).__name__}"` (the first failure
    only), leave the engine untouched, and return False.
  - `async open_wallet(user_id, amount) -> dict`. Checks, in order: 409 `"Accept the disclaimer first"`;
    409 `"You already have a practice wallet"`; `_check_amount(amount)`. `_check_amount` uses
    `settings.wallet_limits` and gives 422 `"Amount must be between ₹10,000 and ₹1,00,00,000"`, with the
    numbers formatted from the settings using `engine.nsecore.inr(x, 0)`.
  - `async reset_wallet(user_id, amount, actor: str | None = None) -> dict`:
    1. `_check_amount` first.
    2. A `retire_wallet` refusal → 409 with that text.
    3. On success: `open_wallet` in the engine, the old row archived in `before`, and an audit row in `after`
       when `actor` is given.
  - `async place(user_id, req: dict) -> tuple[dict, bool]` returns `(order_row, created)`:
    1. A `client_order_id` starting with `SQUAREOFF_PREFIX` → 422 `"Invalid order id"`.
    2. `find_order(user_id, client_order_id)`: if found, return `(row, False)`.
    3. No active wallet → 409 `"Choose a practice amount first"`.
    4. `ex.place`: a `"duplicate"` note returns `(row, False)`.

    Bad enums, an out-of-range qty and bad prices become REJECTED orders through the engine. The API's
    pydantic model already returns 422 for wrong JSON types.
  - `async modify(user_id, order_id, qty=None, limit_price=None, trigger_price=None) -> dict` and
    `async cancel(user_id, order_id) -> dict`: when `result` is None, the reason is `notes[0]`.
    - `"Not your order"` → 404 `"Order not found"`.
    - `"Order not found"` → if `store.get_order` finds the order in the DB and it is this user's, 409
      `"Order is not open"`; otherwise 404 `"Order not found"`.
    - Any other note → 409 with that note.
  - `async on_tick(symbol, ltp, at)`: ignored when `at < live_from`. It records the tick for `feed_status`,
    applies it, saves when the Changes are not empty, and otherwise marks the state dirty.
  - `async on_time()`: saves when the Changes are not empty, and otherwise marks the state dirty (day marks
    may have changed).
  - `async save_if_dirty()` and `async prune(day: date) -> int` (saves the snapshot).
  - `async apply_split(actor, symbol, kind, num, den, ex_date) -> dict`:
    - `ex_date` must be the next trading day after `clock.now()` (from `self.session`), otherwise 409
      `"Apply this on the evening before the ex-date"`.
    - An engine refusal → 409 with `notes[0]`.
    - On success it writes a `corporate_actions` row and an audit row in `after`.
  - `async remove_user(user_id, actor: str) -> int`: runs the engine `remove_user`, with `before` =
    `deactivate_user` and `after` = an audit row.
    After the lock it calls `hub.disconnect_user(user_id, 4403, "Account removed")`.
  - `async reconfigure(new: AppSettings, actor: str, key: str)` is the single path for **every** settings
    key. It writes the settings row (`save_setting`) and an audit row in `after`, then sets
    `self.settings = new`.
    - universe or charges: rebuild with `Exchange(new.exchange_config(), self.session, new_id,
      state=ex.state)`.
    - mis_times: set `self.session.mis_entry_cutoff` and `self.session.squareoff`.
    - Refusals: 409 `f"Still in use: {', '.join(symbols)}"` (universe), 409
      `"Change intraday times while the market is closed"`.
    - If the save fails, the old settings, engine and session times stay.
  - `async candles(symbol, day: date) -> list[dict]`: 404 `"Unknown symbol"` outside the universe. It keeps a
    cache keyed by (symbol, day) and refreshes from the provider at most once per 60 s per key. It returns
    `[{t, o, h, l, c}]`.
  - Read helpers, which need no lock and no DB:
    - `market() -> dict`: `open`, `next_open`, and a `universe` list of `{symbol, ltp, at, stale}`.
    - `feed_status() -> dict` returns:
      - `enabled` (`settings.feed_enabled`)
      - `provider` (`"fake"`)
      - `last_tick_at` (ISO or None)
      - `ticks_last_minute` (a deque of tick times, trimmed to 60 s)
      - `requests_last_minute` (provider calls counted by `note_request()`, a method FeedLoop also calls)
      - `request_limit_per_minute` (None for fake)
      - `stale_symbols`: the sorted universe symbols where `exchange.is_stale` is true, or `[]` while the
        market is closed
- **Engine timing facts the tests must respect:** an order needs a tick within `stale_seconds` before it is
  placed ("Price not live right now" otherwise), and only a tick strictly **after** `placed_at` fills it.
- **Shared helpers in `tests/db/conftest.py`**, used by Tasks 9–13:
  - `ScriptedProvider(ltp=None, candles=None)`: only the three provider methods are public. Its internal
    state is `_ltp: dict`, `_candles: dict[(symbol, date), list[Bar]]`, `_fail: bool` and
    `_ltp_calls: list[list[str]]`, with module-level helper functions `set_ltp(p, ...)` and
    `set_fail(p, flag)`.
  - `clock` = `ManualClock(ist("2026-12-08 10:00"))`
  - `hub` = a `Hub` with a recording inbox
  - `provider` = a `ScriptedProvider`
  - `svc` = a started `ExchangeService(ConnectionDatabase(conn), clock, provider, hub)` that has already
    ticked TCS, INFY and HAL at the clock time
  - `learner` = a user id with the disclaimer accepted and a ₹1,00,000 wallet
  - `admin` = a super_admin user id
  - helpers `one(conn, sql, *args)` and `limit_buy(cid, symbol, qty, price)`, which builds a MIS LIMIT BUY
    request dict
  - `failing_db(conn)` = a `Database` whose `transaction()` raises `psycopg.OperationalError` once armed. `svc` is always built on `failing_db(conn)`, and `arm_db_failure(svc)` arms it

- [ ] **Step 1: Write the failing tests** (in each test, call `clock.advance(1)` before a tick that should
  fill).

```python
async def test_place_limit_then_tick_fills_and_saves(svc, conn, clock, learner):
    order, created = await svc.place(learner, limit_buy("c1", "TCS", 10, 3900.0))
    assert created and order["status"] == "OPEN"
    clock.advance(1); await svc.on_tick("TCS", 3899.0, clock.now())
    assert await one(conn, "select status from orders where id=%s", order["id"]) == "FILLED"
    assert await one(conn, "select count(*) from fills where order_id=%s", order["id"]) == 1
    assert (await store.load_snapshot(conn))[0] == state_to_dict(svc.exchange.state)

async def test_concurrent_duplicate_place_creates_one(svc, conn, learner):
    r = await asyncio.gather(*(svc.place(learner, limit_buy("dup", "TCS", 1, 3900.0)) for _ in range(5)))
    assert sum(created for _, created in r) == 1 and len({o["id"] for o, _ in r}) == 1

async def test_duplicate_after_prune_answered_from_db(svc, clock, learner): ...  # fill, next day, prune, place "c1" again -> (same id, False)

async def test_save_failure_rolls_engine_back(svc, learner):
    arm_db_failure(svc); before = state_to_dict(svc.exchange.state)
    with pytest.raises(SaveFailed): await svc.place(learner, limit_buy("c2", "TCS", 1, 3900.0))
    assert state_to_dict(svc.exchange.state) == before

async def test_lock_serialises_slow_save(...): ...  # call A's save awaits an event; call B starts; B waits; final engine state == DB snapshot
async def test_restart_restores_state(...): ...  # new service on same conn -> same open orders, same wallet cash
async def test_startup_catch_up_fills_from_candles(...): ...  # saved 10:00 with open limit; restart at 10:30:20; retry before 10:31:05 does nothing; at 10:31:05 the 10:30 candle that touches the limit fills it, source "catch_up", outage row, hub got the note
async def test_ticks_before_live_from_ignored(...): ...
async def test_catch_up_failure_blocks_everything(...): ...  # provider fails -> place/open_wallet/on_time -> 503 "Practice exchange is catching up"; outage row has problems; later retry with candles replays from the original gap start
async def test_start_refuses_clock_before_saved_state(...): ...
async def test_reset_refused_with_open_order(...): ...   # 409 "Close open orders and positions first"
async def test_reset_archives_old_wallet(...): ...        # old active=false archived_at set; new active; reset_count == 1
async def test_reset_wallet_limits(...): ...              # 9999 and 10_000_001 -> 422, old wallet untouched; 10000 ok
async def test_save_if_dirty_persists_last_ticks(...): ...
async def test_squareoff_at_1510(...): ...                # MIS position, clock 15:10, on_time -> square-off SELL row OPEN; clock.advance(1); on_tick TCS -> SELL FILLED, position row gone
async def test_squareoff_saves_despite_user_squareoff_like_id(...): ...  # learner places "squareoff-<day>-TCS-<wallet>" -> 422; even a REJECTED row with that id inserted directly does not block the 15:10 save
async def test_events_published_to_owner_only(...): ...
async def test_open_wallet_limits(...): ...               # 9999 -> 422 with message; 10000 ok; second -> 409
async def test_reconfigure_refuses_removing_used_symbol(...): ...
async def test_reconfigure_updates_live_settings(...): ...  # wallet_limits change -> next open_wallet uses it; failing save keeps the old settings
async def test_cancel_pruned_order_409(...): ...           # "Order is not open"
async def test_remove_user_disables_profile(...): ...      # profile disabled, wallets archived, engine has no wallet
async def test_split_ex_date_must_be_next_trading_day(...): ...  # Friday 16:00: Monday ok; Tuesday / today -> 409
async def test_feed_status_counts_ticks_and_stale(...): ...
async def test_candles_cached_per_symbol(...): ...         # two calls in one minute -> one provider call
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(backend): ExchangeService: one lock, one transaction, rollback on save failure, startup catch-up`.

---

### Task 10: Learner API and WebSocket

**Files:**
- Create: `backend/api/__init__.py`, `backend/api/app.py`, `backend/api/me.py`, `backend/api/orders.py`,
  `backend/api/ws.py`
- Test: `tests/backend/test_api_learner.py`, `tests/backend/test_ws.py` (stub service and stub profiles, no
  DB, `fastapi.testclient.TestClient`), `tests/db/test_api_learner_db.py` (the real service)
- **DB-backed API tests** (here and in Tasks 11–13) call the app with
  `httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t")` in the test's own event
  loop, because `TestClient` runs the app on another loop where the test's `AsyncConnection` cannot be used.
  The WebSocket is tested only with stubs. DB-backed tests check pushed messages through a recording `Hub`
  subscription.

**Interfaces:**
- Produces: `AppDeps` dataclass (`settings, service, verifier, profiles, db, hub, admin: object | None =
  None`, with `admin` last; Task 11 narrows its type to `SupabaseAdmin | None`). `create_app(deps: AppDeps) -> FastAPI` sets `app.state.*`, adds
  CORS (`allow_origins=[settings.web_origin]`, `allow_methods=["GET","POST","PATCH","PUT","DELETE"]`,
  `allow_headers=["Authorization","Content-Type"]`, `allow_credentials=False`), maps `Refused` to
  `JSONResponse({"detail": e.detail}, e.status)`, and includes the routers.
- Routes (all except `/health` use `current_user`):
  - `GET /health` (no auth) → `{"status": "ok"|"degraded", "db": bool, "catching_up": bool, "feed": service.feed_status(), "calendar_warning": str|None}`.
    `calendar_warning` is `"Trading calendar for {Y+1} is not loaded"` from 1 December when next year is
    missing.
  - `GET /me` → `{"profile": {...}, "wallet": {...}|null, "reset_count": int, "wallet_limits": {...}}`
  - `POST /me/disclaimer` → 200 profile (repeat calls keep the first time)
  - `POST /wallet` `{"amount": number}` → 201 wallet
  - `POST /wallet/reset` `{"amount": number}` → 200 wallet
  - `POST /orders` with an `OrderIn` body:
    - `client_order_id: str`: 1–64 chars, pattern `^[A-Za-z0-9_-]+$`, and must not start with
      `SQUAREOFF_PREFIX` (422)
    - `symbol: str`: pattern `^[A-Z0-9&_-]{1,32}$`
    - `side: str`, `product: str`, `type: str`, `qty: int`
    - `limit_price: float | None = None`, `trigger_price: float | None = None`

    Returns 201 with the order when created (OPEN or REJECTED), 200 for a duplicate.
  - `PATCH /orders/{order_id}` `{qty?, limit_price?, trigger_price?}` → 200 order. `order_id` is typed
    `uuid.UUID` (422 otherwise), here and on DELETE.
  - `DELETE /orders/{order_id}` → 200 order
  - `GET /market` → `service.market()`
  - `GET /market/{symbol}/candles` → `service.candles(symbol, service.clock.now().date())`, for today's finished
    1-minute bars
- `WS /ws` (Decision 5):
  - If `Origin != web_origin`, close before accept (handshake refused).
  - After accept, the first message must arrive within `settings.ws_auth_timeout` and be
    `{"type":"auth","token":...}`. Otherwise close 4401 `"Not signed in"`.
  - A token that fails verification → 4401. A disabled user or missing profile → 4403.
  - Then send `{"type":"ready"}` and register with the hub.
  - `{"type":"watch","symbols":[...]}` keeps at most the first 50 symbols that are in the universe, replies
    `{"type":"watching","symbols":[...]}`, and sends each watched symbol's current price at once.
  - Any other message type closes 4400 `"Bad message"`.
  - At token `exp` the socket is closed 4401 `"Token expired"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_place_created_201_duplicate_200(client, auth):
    r1 = client.post("/orders", json=LIMIT, headers=auth); r2 = client.post("/orders", json=LIMIT, headers=auth)
    assert (r1.status_code, r2.status_code) == (201, 200) and r1.json()["id"] == r2.json()["id"]
def test_rejected_order_is_201_with_reason(client, auth): ...   # stub returns REJECTED "Market closed"
def test_refused_maps_status_and_detail(client, auth): ...      # stub raises Refused(409, "Choose a practice amount first")
def test_order_not_found_404(client, auth): ...
def test_bad_client_order_id_422(client, auth): ...             # "a|b", "squareoff-x"
def test_bad_symbol_422(client, auth): ...                      # "", "A|B"
def test_candles_route(client, auth): ...                       # stub candles returned; unknown symbol 404
def test_cors_only_web_origin(client): ...                      # preflight from other origin gets no allow-origin header
def test_health_no_auth(client): assert client.get("/health").json()["status"] in ("ok", "degraded")

def test_ws_rejects_bad_origin(client): ...                     # websocket_connect(headers={"origin": "https://evil"}) raises WebSocketDisconnect
def test_ws_needs_auth_first(client): ...                       # ws_auth_timeout=0.2, send nothing -> close code 4401
def test_ws_bad_token_4401(client): ...
def test_ws_disabled_4403(client): ...
def test_ws_watch_gets_prices_for_watched_only(client, hub): ...
def test_ws_user_gets_only_own_events(client, hub): ...
def test_ws_closes_at_token_expiry(client, make_token): ...     # token exp in 1 s -> close 4401 "Token expired"

# tests/db/test_api_learner_db.py: full flow on the real service + ConnectionDatabase
async def test_disclaimer_wallet_order_cancel_flow(...): ...    # a fresh user (no wallet): POST /me/disclaimer, POST /wallet 100000, POST /orders limit (svc already ticked TCS), DELETE /orders/{id} -> wallet free cash back to 100000
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(api): learner routes, market snapshot, authenticated WebSocket`.

---

### Task 11: Admin — invites and users

**Files:**
- Create: `backend/auth/supabase_admin.py`, `backend/api/admin_users.py`, `backend/bootstrap_admin.py`
- Modify: `backend/db/store.py` (admin queries), `backend/api/app.py` (router)
- Test: `tests/backend/test_supabase_admin.py`, `tests/db/test_api_admin_users.py`

**Interfaces:**
- Produces: `AdminError(Exception)` (`status: int`, `message: str`) and `InviteLink` (frozen: `user_id: str`,
  `action_link: str`).
- Produces: `SupabaseAdmin(base_url: str, secret_key: SecretStr, client: httpx2.AsyncClient | None = None)`.
  Every request sends `apikey: <secret>` and **no** `Authorization` header, with a 10 s timeout.
  - `async generate_invite(email, name, redirect_to: str | None) -> InviteLink`:
    `POST {base}/auth/v1/admin/generate_link` with
    `{"type":"invite","email":…, "data":{"name":…}, "redirect_to":…}`. The response is flat: `id` and
    `action_link` are at the top level.
  - `async delete_user(user_id)`: `DELETE {base}/auth/v1/admin/users/{id}`. A 404 counts as done.
  - `async set_banned(user_id, banned: bool)`: `PUT {base}/auth/v1/admin/users/{id}` with
    `{"ban_duration": "876000h"}`, or `"none"` to lift the ban.
  - `user_id` is always `str(uuid.UUID(...))` before it goes into a URL.
  - Errors: 422 with `error_code == "email_exists"` → `AdminError(409, "This email already has an account")`;
    any other non-2xx → `AdminError(502, "Supabase admin call failed")`, without the response body.
- Routes (all `require_admin`; every path id is typed `uuid.UUID`, giving 422 when invalid; every write adds
  an audit row in the same transaction; audit details for invites hold only the email, name and invite id,
  **never the link**):
  - `POST /admin/invites` `{name, email}` → 201 `{"invite": {...}, "link": action_link}`.
    - It calls `generate_invite(email, name, redirect_to=f"{settings.web_origin}/welcome")`.
    - It creates the invites row (`expires_at = now + service.settings.invite_days`) and upserts the
      profile (name, email, role from the invite, `created_by = admin`).
    - An existing pending invite for the email → 409 `"An invite for this email is already pending"`.
    - If the DB transaction fails after Supabase created the user, it calls `delete_user(link.user_id)`
      before re-raising.
  - `GET /admin/invites` → the pending invites (not accepted, not revoked) with `expired: bool`.
  - `POST /admin/invites/{id}/link` → 200 `{"link"}`. Revoked, accepted or expired → 409 `"Invite is no
    longer valid"`.
  - `DELETE /admin/invites/{id}` → revoked = true. If the invited user never accepted, `delete_user` too.
  - `GET /admin/users` → each user's profile + `{active_wallet: {cash, free_cash, start_amount}|null,
    reset_count, open_orders}`.
  - `GET /admin/users/{id}` → `{profile, wallets, orders (latest 50), positions, holdings, lesson_progress}`.
  - `POST /admin/users/{id}/disable` and `/enable`:
    - They set `profiles.disabled` and call `admin.set_banned`.
    - Disable also calls `hub.disconnect_user(id, 4403, "Account disabled")`.
    - Acting on yourself → 409 `"You cannot change your own account here"`.
  - `DELETE /admin/users/{id}` → `service.remove_user(id, actor=admin)`, then `admin.delete_user`. Yourself → 409. An
    `AdminError` after the engine removal returns 502, and repeating the delete is safe.
  - `POST /admin/users/{id}/wallet/reset` `{amount}` → `service.reset_wallet(id, amount, actor=admin)`.
- `bootstrap_admin`: `uv run python -m backend.bootstrap_admin --email E --name N [--redirect-to URL]`
  creates the invite with role `super_admin` and prints only the link and the expiry. It refuses if a
  super_admin profile already exists, unless `--again` is passed.

- [ ] **Step 1: Write the failing tests**

```python
async def test_generate_invite_sends_secret_as_apikey_only():
    seen = {}
    def handler(req): seen.update(req.headers); return httpx2.Response(200, json={"id": "u-1", "action_link": "https://x/verify?t=1"})
    link = await SupabaseAdmin("https://p.supabase.co", SecretStr("sb_secret_x"), httpx2.AsyncClient(transport=httpx2.MockTransport(handler))).generate_invite("a@x.test", "A", None)
    assert link == InviteLink("u-1", "https://x/verify?t=1") and seen["apikey"] == "sb_secret_x" and "authorization" not in seen
async def test_email_exists_maps_to_409(): ...
async def test_other_errors_hide_body(): ...   # 500 with body "secret stuff" -> AdminError(502) and "secret stuff" not in str(err)
async def test_delete_404_is_ok(): ...
async def test_set_banned_body(): ...          # PUT body ban_duration "876000h" / "none"

# DB route tests with a fake SupabaseAdmin that inserts auth.users for generate_invite
async def test_create_invite_then_fresh_link(...): ...  # fake saw redirect_to == f"{web_origin}/welcome"; audit details have no link
async def test_invite_db_failure_deletes_created_user(...): ...
async def test_non_uuid_path_id_422(...): ...
async def test_duplicate_pending_invite_409(...): ...
async def test_revoke_deletes_unaccepted_user(...): ...
async def test_learner_cannot_use_admin_routes(...): ...   # 403 "Admins only"
async def test_disable_disconnects_ws_and_blocks_api(...): ...
async def test_cannot_disable_self(...): ...
async def test_delete_user_removes_from_engine_and_db(...): ...
async def test_admin_resets_wallet_for_user_with_audit(...): ...
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(admin): invites via Supabase admin links, user management, bootstrap CLI`.

---

### Task 12: Admin — settings, feed, lessons, corporate actions, audit

**Files:**
- Create: `backend/api/admin_ops.py`
- Modify: `backend/api/app.py`, `backend/db/store.py`
- Test: `tests/db/test_api_admin_ops.py`

**Interfaces:**
- Routes (all `require_admin`):
  - `GET /admin/settings` → every key and value.
  - `PUT /admin/settings/{key}` `{"value": …}`: `settings_store.validate` (a ValueError gives 422 with its
    message), then **always** `service.reconfigure(dataclasses.replace(service.settings, …), actor, key)`,
    which writes the row and the audit row. Nothing is saved directly.
  - `GET /admin/feed` → `service.feed_status()` (the Task 9 shape). `POST /admin/feed` `{"enabled": bool}`
    is the same as `PUT /admin/settings/feed_enabled`.
  - `GET /admin/lessons` → `[{lesson_slug, status, done_count}]`, from the slugs in lesson_status or
    lesson_progress. `PUT /admin/lessons/{slug}` `{"status": "draft"|"reviewed"}` upserts lesson_status with
    `changed_by` and adds an audit row. The slug must match `^[a-z0-9-]{1,80}$` (422 otherwise).
  - `POST /admin/corporate-actions` `{symbol, kind: "split"|"bonus", ratio_num: int (1–1000), ratio_den:
    int (1–1000), ex_date: date}` → `service.apply_split`. 201 `{"action": {...}, "holdings_changed": n}`.
  - `GET /admin/audit?limit=100` (1–500), newest first.
  - `GET /admin/outages?limit=50`, newest first.

- [ ] **Step 1: Write the failing tests**

```python
async def test_put_mis_times_while_open_409(...): ...       # clock 11:00 -> 409 "Change intraday times while the market is closed"
async def test_put_mis_times_after_close_applies(...): ...  # clock 16:00 -> svc.session.squareoff == time(15,5)
async def test_put_universe_refuses_used_symbol(...): ...   # open order in TCS, universe without TCS -> 409 "Still in use: TCS"
async def test_put_invalid_setting_422(...): ...
async def test_put_wallet_limits_applies_live(...): ...     # then POST /wallet below new min -> 422
async def test_feed_switch(...): ...                        # POST /admin/feed {"enabled": false} -> svc.feed_status()["enabled"] is False and GET /admin/feed shows it
async def test_lesson_status_flip_and_counts(...): ...
async def test_corporate_action_applies_and_audits(...): ...  # clock Friday 16:00, ex_date Monday
async def test_corporate_ratio_out_of_range_422(...): ...
async def test_audit_lists_newest_first(...): ...
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
- [ ] **Step 5: Commit** with the message `feat(admin): settings, feed switch, lesson status, corporate actions, audit and outages`.

---

### Task 13: Feed loop, server entry, runbook, end-to-end

**Files:**
- Create: `backend/feed.py`, `backend/main.py`, `backend/README.md`
- Test: `tests/db/test_feed.py`, `tests/db/test_end_to_end.py`, `tests/backend/test_main.py`

**Interfaces:**
- Produces: `FeedLoop(service: ExchangeService, provider: MarketDataProvider, clock: Clock, tick_seconds: float)`.
  - `async run_once() -> None`:
    - If catching up, call `service.retry_catch_up()` (it decides itself whether enough time has passed) at
      most once every 10 s, and do nothing else.
    - If `service.settings.feed_enabled` and the market is open: `get_ltp(universe)` in batches of 50
      (calling `service.note_request()` per batch), then `service.on_tick(symbol, ltp, clock.now())` for each
      symbol.
    - Otherwise (not catching up), always `service.on_time()`.
    - Once per trading day after 15:30: `service.prune(today)`.
    - `service.save_if_dirty()` every 30 s.
  - `async run_forever(stop: asyncio.Event)` calls `run_once` every `tick_seconds` and logs each failure in
    one line (exception type only), never stopping on one.
- Produces: `build_app(settings: Settings | None = None) -> FastAPI` with a lifespan that runs these steps:
  1. `settings.require("database_url", "supabase_url", "supabase_secret_key")`, the first statement, before
     any connection opens
  2. `PoolDatabase.open()`
  3. `service.start()`
  4. `set_endpoint(public_url)` if set
  5. start `FeedLoop.run_forever` as a task
  6. on shutdown: stop the loop, `save_if_dirty()`, close the pool

  `python -m backend.main` runs uvicorn on `127.0.0.1:8000`.
- `backend/README.md` covers:
  - filling `.env` (Session pooler string; never paste keys in chat)
  - the Supabase dashboard settings:
    - sign-ups off and anonymous sign-ins off
    - email link expiry 86400 s
    - asymmetric (ES256) JWT signing keys
    - Site URL and Redirect URLs include `WEB_ORIGIN` and `{WEB_ORIGIN}/welcome`
  - `uv run python -m backend.db.migrate`
  - `uv run python -m backend.bootstrap_admin`
  - `uv run python -m backend.main`
  - `DEV_CLOCK_START` for off-hours practice, **only against a scratch database**
  - running tests: `TEST_DATABASE_URL` is a second, empty Supabase project, never the real one

- [ ] **Step 1: Write the failing tests**

```python
async def test_run_once_ticks_universe_in_market_hours(...): ...   # ScriptedProvider counts get_ltp batches: 100 symbols -> 2 calls
async def test_run_once_outside_hours_no_ticks_but_on_time(...): ...
async def test_prune_once_after_close(...): ...
async def test_failure_does_not_stop_loop(...): ...                 # provider raises once; next run_once ticks
async def test_run_once_skips_ticks_when_feed_disabled(...): ...    # reconfigure feed_enabled False -> no get_ltp call, on_time still ran
async def test_catching_up_retries_and_resumes(...): ...

def test_build_app_requires_settings(monkeypatch):
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    s = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x", supabase_url="http://127.0.0.1:1")
    with pytest.raises(RuntimeError, match="SUPABASE_SECRET_KEY"):
        with TestClient(build_app(s)): pass

async def test_end_to_end_limit_order_fills(...):
    # create_app(deps) via httpx2 ASGITransport, ConnectionDatabase, ManualClock 10:00, ScriptedProvider, stub verifier,
    # and a recording Hub subscription for the user watching TCS.
    # feed.run_once() at 10:00 (live price) -> disclaimer -> wallet 100000 -> POST /orders limit BUY TCS 10 @ 3900
    # clock.advance(1); set_ltp(provider, TCS=3899.0); feed.run_once()
    # recorded messages: price first, then order FILLED and fill events
    # GET /me wallet cash == 100000 - 38990 - charges; fills row exists
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.** `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(backend): feed loop, server entry, runbook, end-to-end test`.

---

## Out of scope (later plans)

- Groww provider, daily TOTP login, live feed connection, 15:45 day saver, Storage bucket, launchd,
  caffeinate, daily log rotation, Cloudflare tunnel (Plan 3).
- Web app and Playwright end-to-end (Plan 4). Lessons content (Plan 5).
- **NSE 2027 holiday list:** a data change, needed before 2027-01-01. Until then `/health` shows the
  calendar warning.
