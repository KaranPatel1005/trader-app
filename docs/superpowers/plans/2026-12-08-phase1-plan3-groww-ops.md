# Phase 1 Plan 3: Groww Price Feed + Running on the Mac (Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **No worktree.** The owner asked for this plan to run in the main checkout `~/Desktop/Trader-App` on branch
> `phase1-plan3-ops`. Do not create a worktree. Leave the untracked `.agents/`, `.claude/`, `.idea/` and
> `skills-lock.json` alone.

**Goal:** Real Groww prices for the practice exchange, with nobody at the keyboard. This plan adds:
- a daily automatic TOTP login
- a live feed, with batch-LTP fallback
- a "Prices delayed" signal
- the 15:45 day saver that writes into a private Storage bucket
- launchd services, `caffeinate` during market hours, and daily log rotation
- a Cloudflare quick tunnel whose address the backend publishes in `backend_endpoint`

**Architecture:**
- **The SDK sits behind one class.** The Groww SDK (`growwapi`, synchronous) is reached only through
  `PricesOnlyClient`, an allowlist wrapper that exposes no order, portfolio or funds call. `GrowwProvider`
  uses that wrapper and implements the existing three-method `MarketDataProvider`.
- **One session object owns the token.** `GrowwSession` holds the day's access token in memory only. It reads
  the two Keychain items, mints the token with pyotp, and decides when to log in again.
- **`FeedLoop` gets its prices from a `PriceSource`:**
  - Fake: today's poll-everything behaviour.
  - Groww: live-feed snapshot first, batch LTP for whatever the feed is not delivering.
- **A new `DailyJobs` loop runs the clock-driven chores:** the login schedule, the day saver, keep-awake, the
  tunnel-address watcher and plain-log rotation.
- **launchd keeps two user agents alive:** the backend and `cloudflared`.

**Tech Stack:** Python 3.14, uv, FastAPI, httpx2, psycopg 3 (all as in Plan 2). New: `growwapi==1.5.0`
(official Groww SDK; resolves on 3.14 with pandas 2.3.3, protobuf 5.29.6, nats-py 2.17), `pyotp`. macOS:
`/usr/bin/security`, `/usr/bin/caffeinate`, `launchctl`, `cloudflared` (Homebrew, installed by the owner).

**Spec:** `docs/superpowers/specs/2026-12-07-phase1-design.md` §7 (price feed), §8 (day saver), §11 (feed
health), §14 (running on the Mac), §15 (provider safety test), §16 (owner to-dos), §17 (daily login).
Engine host contract: `backend/exchange/README.md`. Plan 2 (merged): `docs/superpowers/plans/2026-12-08-phase1-plan2-backend-api.md`.

## Global Constraints

- **No real order ever reaches a broker.**
  - The app's code has no order path.
  - `MarketDataProvider` and `GrowwProvider` expose exactly `get_ltp`, `get_quote` and `get_intraday_candles`.
  - The SDK object is reachable only inside `PricesOnlyClient`, which forwards an explicit allowlist.
  - No file under `backend/` names an SDK order, portfolio, margin or funds method (spec §2, §7, §15).
- **Secrets stay out of the open.**
  - The Groww TOTP token and TOTP secret live only in the macOS Keychain, never in `.env`, git, logs, test
    output, exception messages, `repr` or the browser.
  - The access token lives in memory only (spec §7, §17).
  - Every log line about a Groww or Storage failure carries the exception **type name only**, never its message.
  - The owner stores the secrets with the command in the runbook, which prompts and never takes the value as an
    argument.
- **Rate budget** (spec §3, §7):
  - Groww allows 10/s and 300/min for live data, shared by all users.
  - The backend keeps itself to **8/s and 250/min** for every Groww data call (LTP, quote, candles,
    instruments) through one shared limiter.
  - It never makes a provider call per user.
  - Token minting is capped at **120 attempts a day** (Groww allows 150/24 h). On-demand attempts outside
    08:45–15:30 on trading days share a separate sub-cap of **10**, so the scheduled 08:45 login plus 5-minute
    retries to 15:30 (82 attempts) always fit (Decision 3).
- **The admin feed kill switch stops every use of the Groww key** (Decision 14).
- **Times are IST.**
  - Login at **08:45** on trading days. A token is valid until the next **06:00**. A failed login retries
    every **5 minutes** (spec §17).
  - Day saver from **15:45** (spec §8).
  - Session 09:15–15:30.
- **Fallback polling** (spec §7): batches of at most **50** symbols. Every **~3 s** for symbols with open
  orders or positions, every **~30 s** for the rest.
- **Day saver** (spec §8):
  - Private bucket `stock-days`, object `YYYY/MM/DD/SYMBOL.json.gz`.
  - One file per (symbol, day) however many users traded it.
  - Recorded in `stock_days(symbol, day, storage_path, bars, saved_at)`, with `storage_path` =
    `stock-days/YYYY/MM/DD/SYMBOL.json.gz`.
- **Tests:**
  - `uv run pytest -q -W error` passes with 0 skipped.
  - No test reaches Groww, Cloudflare, Supabase, the real Keychain, `launchctl` or `caffeinate`. Each of those
    is injected as a fake.
  - The DB-rule from Plan 2 holds: never `DATABASE_URL`; never print either database URL.
- **Commits:** as `KaranPatel1005 <kgkaran97@gmail.com>` (repo-local config), with no Claude attribution of
  any kind.

## Decisions this plan makes (spec gaps and conflicts)

1. **TOTP login uses two Keychain items, not three.**
   - The SDK's TOTP flow (`GrowwAPI.get_access_token(api_key=<TOTP token>, totp=<6 digits>)`) needs the
     **TOTP token** and the **TOTP secret** from Groww's API-keys page.
   - The key + secret flow needs a manual approval every day, which defeats §17.
   - Keychain service `trader-app.groww`, accounts `totp_token` and `totp_secret`.
   - The runbook tells the owner to generate the TOTP pair, not the key/secret pair.
2. **SDK via an allowlist wrapper, calls in a thread.**
   - The SDK is synchronous, so every call runs in `asyncio.to_thread`.
   - `PricesOnlyClient.__init__` takes the `GrowwAPI` object and keeps it in a name-mangled slot.
   - Its only methods are `ltp`, `quote`, `candles`, `exchange_token` and `make_feed`.
   - `make_feed()` returns a `PricesOnlyFeed` (`__slots__ = ("__feed",)`, no `__getattr__`), whose only
     methods are `subscribe_ltp`, `get_ltp` and `unsubscribe_ltp`.
   - **SDK exceptions are translated inside `groww_client.py`.** Every method catches
     `GrowwAPIAuthenticationException` and `GrowwAPIAuthorisationException` and raises `TokenRejected()`. Any
     other exception becomes `ProviderUnavailable(type(e).__name__) from None`. Both classes live in
     `backend/market/provider.py`. So **`growwapi` is imported in `groww_client.py` only**, and no other file
     names an SDK class.
   - The `growwapi` and `nats` loggers are set to WARNING, so the SDK cannot log request headers at INFO.
3. **Login happens on demand as well as at 08:45.**
   - Any provider call without a valid token first tries to log in, at most one attempt per 5 minutes. This
     covers a restart mid-session, and a catch-up whose candles are needed before 08:45.
   - **Attempt budget** (a deviation from spec §17, which sets no cap): 120 a day in all. On-demand attempts
     outside the window 08:45–15:30 on trading days count against a sub-cap of 10, so overnight backfill or
     catch-up can never use up the attempts the trading day needs. 08:45 plus retries every 5 minutes to 15:30
     is 82 attempts.
   - The scheduled 08:45 login runs on trading days only.
   - After 06:00 IST the old token is dropped, whether or not Groww has rejected it yet.
4. **The live feed runs in polling mode on its own thread.**
   - `GrowwFeed.subscribe_ltp(instruments)` is called without a callback, and `feed.get_ltp()` is read from
     the event loop every second through `to_thread`.
   - Exchange tokens come from `get_instrument_by_exchange_and_trading_symbol`, cached after login.
   - A symbol counts as **live** if its `tsInMillis` is at most 10 s old and newer than the last one taken.
     Any symbol not live is due for batch LTP on the 3 s / 30 s schedule.
   - So a silent or dropped feed degrades to polling symbol by symbol, with no mode switch.
   - The feed is rebuilt when it is broken or delivers nothing fresh during market hours, with backoff
     1, 2, 4, 8, then 15 minutes (reset after fresh data). Only one feed object is alive at a time.
   - **Universe changes:** on every `maintain` step, `LiveFeed` compares `symbols()` with its subscribed set,
     and subscribes the additions and unsubscribes the removals.
   - The feed object is reached only through `PricesOnlyFeed` (Decision 2), never the raw `GrowwFeed`.
   - `FEED=groww` runs `FeedLoop` with `tick_seconds = 1.0` (setting `groww_tick_seconds`).
5. **"Prices delayed"** means: market open, feed enabled, not catching up, and no price applied for 60 s, or
   no valid token.
   - It is reported as `delayed` in `GET /health`, `GET /market` (`backend/api/orders.py`, through
     `service.market()`) and admin `GET /admin/feed`.
   - The public `/health` carries only status, db, catching_up, delayed and the provider name. Login
     internals and request counts stay in the admin-only `GET /admin/feed`, because `/health` is reachable
     through the tunnel without a login. **This changes Plan 2's `/health`**, which embedded the whole
     `feed_status()`.
   - It is pushed to every WebSocket as `{"type": "feed", "delayed": bool}` when it changes.
   - New-order rejection stays the engine's existing stale rule ("Price not live right now" for a symbol with
     no price for 60 s, spec §6). It already covers market orders, and pending orders keep waiting.
6. **Candle times.** The SDK returns naive ISO strings, which are read as IST.
   - Only bars with 09:15 ≤ t < 15:30 on the requested day are kept.
   - `get_intraday_candles` uses `get_historical_candles` (`groww_symbol="NSE-SYMBOL"`,
     `candle_interval="1minute"`, start `D 09:15:00`, end `D 15:30:00`), not the deprecated method.
7. **Quote.** `ltp = last_price`, and `open`, `high`, `low` come from `ohlc`.
   `prev_close = round(last_price - day_change, 2)`, falling back to `ohlc.close` when `day_change` is missing. `at` is `last_trade_time` (epoch ms) in IST,
   or `clock.now()` when it is missing.
8. **The bucket is created by API, not migration.**
   - At startup, `StorageClient.ensure_bucket()` sends `POST /storage/v1/bucket`
     `{"id":"stock-days","name":"stock-days","public":false}`, and treats "already exists" as success.
   - This avoids a `storage` schema in the test shim.
   - The bucket has no policies, so only the secret key can read it.
   - Reading saved days for the review screen is Plan 4.
9. **Day saver order.**
   - Upload first (`x-upsert: true`), then `insert … on conflict do nothing`, so a failure between the two is
     repaired by the next run.
   - It runs every 5 minutes while anything is pending:
     - for today, from 15:45
     - for earlier days, at any time (a Mac that slept through 15:45 backfills)
   - At most 20 files per run.
   - Days older than `GIVE_UP_AFTER_DAYS = 85` are given up, with one warning each. This is a conservative
     choice (the documented history depth for 1-minute candles is unconfirmed), not a provider fact.
   - The bucket is ensured lazily: `DaySaver` calls `storage.ensure_bucket()` before its first upload, and
     again after any failure, until it succeeds once. The startup call is only an early attempt.
   - An empty candle list is not saved, and is retried next run.
10. **Keep-awake** runs `/usr/bin/caffeinate -i -w <backend pid>` from **08:25 to 16:00 IST** on trading days,
    and stays on past 16:00 (up to 16:30) while the day saver still has today's files pending. `-w` ends it if
    the backend dies. The runbook says:
    - The rule is "wake time ≥ window start". The optional `sudo pmset repeat wake MTWRF 08:30:00` wakes a
      sleeping Mac at 08:30, inside the window.
    - A closed lid on battery still sleeps.
    - The Mac must stay logged in and only sleep. After a reboot the owner logs in before 08:25, since launchd
      user agents start at login and FileVault rules out automatic login.
11. **Tunnel address.**
    - `cloudflared` runs with `--metrics 127.0.0.1:20241`.
    - `DailyJobs` reads `http://127.0.0.1:20241/quicktunnel` every 30 s. If `hostname` matches
      `^[a-z0-9-]+\.trycloudflare\.com$` and differs from the last one written, it writes `https://<hostname>`
      to `backend_endpoint`.
    - When `PUBLIC_URL` is set (a later named tunnel), it is written once at startup as today, and the watcher
      is off.
12. **Logs.**
    - The backend logs to `LOG_DIR/backend.log` through `TimedRotatingFileHandler(when="midnight",
      backupCount=14)`, and to stderr only when stderr is a terminal.
    - A `RedactingFormatter` on every handler redacts the **fully formatted** text, traceback included. It
      replaces JWT-like strings (`eyJ…`), `sb_secret_…`, and `Bearer …` values with `[redacted]`.
    - `main()` runs `uvicorn.run(…, log_config=None)`, so uvicorn's loggers go through the same root
      handlers.
    - `threading.excepthook` and `sys.excepthook` log the exception type name only.
    - The backend plist sets `PYTHONUNBUFFERED=1`.
    - launchd's stdout/stderr files (`launchd-backend.log`, `tunnel.log`) are copied and truncated daily by
      `DailyJobs`, keeping 7. Rotation is idempotent across restarts: when the dated copy already exists, the
      live file is appended to it, not written over it.
    - `LOG_DIR` defaults to `~/Library/Logs/TraderApp`.
13. **`FEED=groww` refuses `DEV_CLOCK_START`.** Settings refuse the pair, because real prices with a fake clock
    would corrupt the saved state. With `DEV_CLOCK_START` set (fake feed), the backend writes no
    `backend_endpoint` and runs no tunnel watcher, so the dev-only `/docs` never goes public.
14. **The kill switch.** With `feed_enabled = False` the Groww key is not used at all:
    - no scheduled or on-demand login (`GrowwSession.client()` raises `NotLoggedIn` without an attempt)
    - no `maintain`/rebuild; the live feed is unsubscribed and dropped
    - no day-saver run
    - no `live.start()`

    The only exception is what Plan 2 already allows: a catch-up that needs no provider call.
    `GrowwSession` reads the switch through `enabled: Callable[[], bool]`.
15. **The installed services run from a deploy checkout outside `~/Desktop`, `~/Documents` and
    `~/Downloads`.** macOS privacy protection (TCC) blocks launchd agents from those folders. The installer
    refuses a repo path under them. The runbook has the owner clone `~/TraderApp` from this repo, copy `.env`
    there themselves, and install the agents from that copy. Development and tests stay in
    `~/Desktop/Trader-App`.

## Review Focus

1. **A Groww error message or `repr` contains the token or TOTP secret.** The SDK's exception text may echo
   request data. Nothing logs or re-raises it.
   → Task 2 `test_login_failure_logs_type_only` and Task 3 `test_provider_error_hides_message`.
2. **The backend restarts at 11:00, or a catch-up before 08:45 needs candles.** The first provider call logs
   in on demand, and a failed attempt is not repeated within 5 minutes.
   → Task 2 `test_on_demand_login_before_0845_and_retry_spacing`.
3. **The backend runs overnight.** At 06:00 the old token is dropped, a call at 07:00 triggers a fresh login,
   and 08:45 does not log in a second time when the token is already today's.
   → Task 2 `test_token_dropped_at_0600_and_no_double_login`.
4. **The live feed stays connected but goes silent, or only some symbols arrive.** Exactly the silent symbols
   get batch LTP on the 3 s / 30 s schedule, and the request budget is never exceeded.
   → Task 5 `test_silent_symbols_fall_back_hot_3s_cold_30s` and `test_poll_respects_limiter`.
5. **The Mac slept through 15:45, or Storage failed once.** The next run saves the missing days, writes no
   duplicate row, and leaves no orphaned row.
   → Task 6 `test_backfills_earlier_day_and_is_idempotent` and `test_upload_failure_writes_no_row`.
6. **The admin switches the feed off mid-session.** Over a simulated day, no login, subscribe, LTP, candle
   or Storage call is made until the feed is switched back on. → Task 7 `test_kill_switch_stops_all_groww_use`.

---

## File Structure

```
backend/
  settings.py              # MODIFY: feed "groww", log_dir, tunnel_metrics_url; refuse groww + DEV_CLOCK_START
  logs.py                  # NEW: setup_logging(settings), RedactingFormatter, rotate_plain(path, keep, day)
  market/
    provider.py            # MODIFY: ProviderUnavailable, NotLoggedIn
    keychain.py            # NEW: read_secret(account) via /usr/bin/security (runner injectable)
    limiter.py             # NEW: RateLimiter(per_second, per_minute, clock-free monotonic)
    groww_client.py        # NEW: PricesOnlyClient (the only place GrowwAPI/GrowwFeed are touched)
    groww_session.py       # NEW: GrowwSession: token in memory, login schedule, status
    groww.py               # NEW: GrowwProvider(session, limiter, clock)
    groww_feed.py          # NEW: LiveFeed (subscribe, snapshot, rebuild)
    sources.py             # NEW: PriceSource protocol, PollAll (fake), GrowwPrices (live + fallback)
  feed.py                  # MODIFY: FeedLoop takes a PriceSource
  service.py               # MODIFY: provider_name/limit, hot_symbols(), delayed flag, feed event
  events.py                # MODIFY: Hub.publish_feed(delayed)
  daysaver.py              # NEW: DaySaver (pending days -> candles -> gzip -> Storage -> stock_days)
  storage.py               # NEW: StorageClient (ensure_bucket, upload) over httpx2
  jobs.py                  # NEW: DailyJobs (login, day saver, keep-awake, tunnel watcher, log rotation)
  ops/
    keepawake.py           # NEW: KeepAwake (caffeinate subprocess, injectable spawner)
    tunnel.py              # NEW: read_quicktunnel(client, url) -> str | None
  main.py                  # MODIFY: wire provider by FEED, DailyJobs task, logging
  db/store.py              # MODIFY: pending_stock_days, insert_stock_day
ops/
  launchd/com.traderapp.backend.plist.in
  launchd/com.traderapp.tunnel.plist.in
  install_services.py      # NEW: render + launchctl bootstrap/bootout (--dry-run, --uninstall)
tests/backend/…            # one test file per new module (names in each task)
tests/db/test_daysaver.py, tests/db/test_feed_groww.py
```

---

### Task 1: Dependencies, settings, Keychain reader, logging with redaction and rotation

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `backend/settings.py`, `.env.example`
- Create: `backend/market/keychain.py`, `backend/logs.py`
- Test: `tests/backend/test_keychain.py`, `tests/backend/test_logs.py`, `tests/backend/test_settings.py` (add)

**Interfaces:**
- Produces:
  - `Settings`:
    - `feed: Literal["fake", "groww"] = "fake"`
    - `log_dir: Path = Path.home() / "Library/Logs/TraderApp"`
    - `tunnel_metrics_url: str = "http://127.0.0.1:20241"`
    - `groww_tick_seconds: float = 1.0`
    - a model validator raising `ValueError("FEED=groww cannot run with DEV_CLOCK_START")`
  - `keychain.SERVICE = "trader-app.groww"`, `ACCOUNTS = ("totp_token", "totp_secret")`.
  - `keychain.SecretMissing(Exception)`. Its message names the account and the runbook section, never a value.
  - `keychain.read_secret(account: str, run=subprocess.run) -> SecretStr`:
    - runs `["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"]` with
      `capture_output=True, text=True, timeout=10`
    - strips the value and returns it as a `SecretStr`
    - raises `SecretMissing` on a non-zero exit or an empty value
  - `logs.RedactingFormatter(logging.Formatter)`. Its `format(record)` calls `super().format(record)`, which
    includes the traceback, and then replaces these patterns in the whole string with `[redacted]`:
    - `eyJ[\w-]+\.[\w-]+\.[\w-]+`
    - `sb_secret_\w+`
    - `(?i)bearer\s+\S+`
  - `logs.setup_logging(settings) -> None`:
    - root at INFO
    - a `TimedRotatingFileHandler(log_dir/"backend.log", when="midnight", backupCount=14, encoding="utf-8")`
      with `RedactingFormatter`
    - a stderr handler only if `sys.stderr.isatty()`
    - `growwapi`, `nats`, `urllib3`, `httpx2` and `httpcore` loggers at WARNING
    - creates `log_dir` and then `os.chmod(log_dir, 0o700)`, which also tightens an existing directory
    - sets `threading.excepthook` and `sys.excepthook` to log `"unhandled %s"` with the exception type name only
  - `logs.rotate_plain(path: Path, keep: int, day: date) -> bool`:
    - appends `path`'s content to `path.with_name(f"{path.name}.{day:%Y-%m-%d}")` (creating it if absent, so a
      second call on the same day after a restart never loses the first copy), truncates `path`, then deletes
      the oldest dated copies beyond `keep`
    - returns False when `path` is missing or empty

- [ ] **Step 1: Add dependencies.** Run `uv add "growwapi==1.5.0" pyotp`, then `uv run python -c "import growwapi, pyotp"`. Expected: no output, exit 0.
- [ ] **Step 2: Write the failing tests**

```python
def test_read_secret_runs_security_with_service_and_account():
    calls = []
    def run(args, **kw):
        calls.append((args, kw)); return subprocess.CompletedProcess(args, 0, "s3cr3t\n", "")
    assert read_secret("totp_token", run=run).get_secret_value() == "s3cr3t"
    assert calls[0][0] == ["/usr/bin/security", "find-generic-password", "-s", "trader-app.groww",
                           "-a", "totp_token", "-w"]

@pytest.mark.parametrize("rc,out", [(44, ""), (0, "  \n")])
def test_missing_or_empty_secret_raises_without_value(rc, out):
    run = lambda args, **kw: subprocess.CompletedProcess(args, rc, out, "security: SecKeychainSearch… s3cr3t")
    with pytest.raises(SecretMissing) as e:
        read_secret("totp_secret", run=run)
    assert "totp_secret" in str(e.value) and "s3cr3t" not in str(e.value)

def test_redacting_formatter_masks_message_and_traceback(tmp_path): ...
    # log.exception("token eyJa.b.c Bearer abc sb_secret_xyz") inside `except RuntimeError("eyJq.r.s")`;
    # the file holds three+ [redacted] and none of the values, traceback included
def test_thread_exception_logs_type_only(tmp_path, capsys): ...  # a Thread raising RuntimeError("eyJq.r.s") -> file has "RuntimeError", no "eyJ" in file or stderr
def test_rotate_plain_same_day_twice_keeps_both(tmp_path): ...    # write "a", rotate; write "b", rotate same day -> dated copy == "ab" 

def test_setup_logging_writes_file_with_0700_dir(tmp_path): ...   # log_dir pre-created 0o755 -> 0o700 after setup; file exists after a log call

def test_rotate_plain_copies_truncates_and_keeps_7(tmp_path): ...  # 9 rotations on 9 days -> 7 dated copies, live file empty

def test_groww_feed_refuses_dev_clock():
    with pytest.raises(ValidationError, match="DEV_CLOCK_START"):
        Settings(_env_file=None, feed="groww", dev_clock_start="2026-12-08T10:00:00+05:30")
```

- [ ] **Step 3: Run them and see them fail.** Run `uv run pytest tests/backend/test_keychain.py tests/backend/test_logs.py tests/backend/test_settings.py -q`. Expected: ImportError, or failures on the new fields.
- [ ] **Step 4: Implement** the interfaces above. Add to `.env.example`, commented out:
  - `FEED=groww`
  - `LOG_DIR=`
  - `TUNNEL_METRICS_URL=`
  - a line saying the Groww secrets are **not** in `.env` but in the Keychain (runbook §Groww)
- [ ] **Step 5: Run the tests and see them pass.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 6: Commit** with the message `feat(backend): groww deps, keychain reader, redacted rotating logs, feed setting`.

---

### Task 2: GrowwSession, the daily login

**Files:**
- Create: `backend/market/groww_session.py`, `backend/market/groww_client.py` (the `PricesOnlyClient` shell only: the constructor plus the `login` factory; Task 3 fills in its data methods)
- Modify: `backend/market/provider.py` (add `class ProviderUnavailable(Exception)` and `class NotLoggedIn(ProviderUnavailable)`)
- Test: `tests/backend/test_groww_session.py`

**Interfaces:**
- Consumes: `keychain.read_secret`, `Clock`, `SessionClock` (trading days).
- Produces: `PricesOnlyClient.login(token_value: SecretStr, totp_code: str) -> PricesOnlyClient`.
  - It is a staticmethod.
  - It calls `GrowwAPI.get_access_token(api_key=token_value.get_secret_value(), totp=totp_code)`, then
    `GrowwAPI(access_token)`, and wraps the result.
  - Its `__repr__` is `"PricesOnlyClient()"`.
- Produces: `GrowwSession(clock, sessions: SessionClock, enabled: Callable[[], bool], read=read_secret, login=PricesOnlyClient.login, totp=default_totp)`.
  - `default_totp(secret: SecretStr) -> str` returns `pyotp.TOTP(secret.get_secret_value()).now()`. It is
    unwrapped only inside the worker thread.
  - **Constants:**
    - `LOGIN_AT = time(8, 45)`
    - `EXPIRES_AT = time(6, 0)`
    - `RETRY = timedelta(minutes=5)`
    - `DAILY_ATTEMPT_CAP = 120`
    - `OFF_WINDOW_CAP = 10`: on-demand attempts outside 08:45–15:30 on trading days (Decision 3)
    - `WINDOW_END = time(15, 30)`
  - `async client() -> PricesOnlyClient`:
    - returns the cached client if its token is still valid, meaning minted after the most recent 06:00 IST
      boundary
    - otherwise calls `ensure_login(force=False)`, and raises `NotLoggedIn("Price feed not logged in")` if
      there is still no client
    - raises `NotLoggedIn` at once, with no attempt, when `enabled()` is False
  - `async ensure_login(force: bool = False) -> bool`:
    - The attempt is made unless one of these holds (`force` skips only the retry spacing, never the cap):
      - an attempt happened less than `RETRY` ago
      - today's attempts reached `DAILY_ATTEMPT_CAP`
      - the attempt is outside the trading-day window and today's off-window attempts reached `OFF_WINDOW_CAP`
      - `enabled()` is False
    - The attempt runs in `to_thread`:
      1. read both secrets
      2. compute the code
      3. `login`
    - It is serialised by an `asyncio.Lock`, so concurrent callers share one attempt.
    - On failure it stores `last_error = type(e).__name__`, logs `"groww login failed: %s"` with the type
      name only, and returns False.
  - `due(now) -> bool`: True on a trading day at or after `LOGIN_AT`, when the client is missing or its token
    is from before today's 06:00.
  - `status() -> dict` returns these keys:
    - `logged_in` (bool)
    - `logged_in_at`
    - `last_error`
    - `next_try_at`
    - `attempts_today`
    - `message`, which is `"Price feed not logged in"` when not logged in, else `None`
  - `on_rejected()` drops the client. The provider calls it on `TokenRejected`.

- [ ] **Step 1: Write the failing tests.** They use a `ManualClock`, a fake `read`, and a fake `login` that records calls and can raise.

```python
async def test_due_at_0845_on_trading_day_only(): ...          # 08:44 False, 08:45 True; Saturday 08:45 False
async def test_login_reads_two_keychain_items_and_totp(): ...  # read called with "totp_token", "totp_secret"; login got the 6-digit code from totp(secret)
async def test_on_demand_login_before_0845_and_retry_spacing(): ...
    # 07:00 client() -> login attempted; login raises -> NotLoggedIn; 07:03 client() -> no new attempt; 07:05 -> attempt
async def test_token_dropped_at_0600_and_no_double_login(): ...
    # logged in 08:45 day 1; day 2 05:59 client() cached; 06:00 client() -> new login; 08:45 due() False
async def test_daily_cap_120_attempts(): ...                   # force=True still stops at 120; resets next day
async def test_overnight_failures_leave_the_trading_day_its_attempts(): ...
    # logins fail; on-demand callers every minute from 00:00 -> only 10 attempts before 08:45;
    # attempts still happen at 08:45 and at 12:00
async def test_disabled_feed_never_attempts(): ...             # enabled() False -> client() raises NotLoggedIn, login never called
def test_default_totp_on_secretstr(): ...                      # default_totp(SecretStr("JBSWY3DPEHPK3PXP")) is 6 digits
async def test_concurrent_callers_share_one_attempt(): ...     # gather 5 client() -> login called once
async def test_login_failure_logs_type_only(caplog): ...
    # login raises RuntimeError("bad totp s3cr3t eyJx.y.z"); caplog text has "RuntimeError", not "s3cr3t", not "eyJ"
def test_status_and_repr_hold_no_secret(): ...                 # repr(session), str(status()) contain neither secret
```

- [ ] **Step 2: Run them and see them fail.** Run `uv run pytest tests/backend/test_groww_session.py -q`. Expected: ImportError.
- [ ] **Step 3: Implement** `GrowwSession` and the `PricesOnlyClient.login` factory. Read the secrets per attempt and keep neither of them on the instance. Keep only the client.
- [ ] **Step 4: Run them and see them pass.** Run `uv run pytest tests/backend/test_groww_session.py -q -W error`. Expected: PASS.
- [ ] **Step 5: Commit** with the message `feat(market): groww daily TOTP login with in-memory token`.

---

### Task 3: PricesOnlyClient, RateLimiter, GrowwProvider and the safety tests

**Files:**
- Create: `backend/market/limiter.py`, `backend/market/groww.py`
- Modify: `backend/market/groww_client.py`, `backend/market/provider.py` (add `class TokenRejected(ProviderUnavailable)`), `tests/backend/test_provider_safety.py`
- Test: `tests/backend/test_limiter.py`, `tests/backend/test_groww_provider.py`

**Interfaces:**
- Produces: `RateLimiter(per_second=8, per_minute=250, now=time.monotonic, sleep=asyncio.sleep)`.
  - `async acquire() -> None` waits until both windows have room. It is FIFO-fair through an `asyncio.Lock`.
  - `used_last_minute() -> int`.
- Produces: the `PricesOnlyClient` data methods. They are sync, and called only via `to_thread`:
  - `ltp(symbols: list[str]) -> dict[str, float]` calls
    `get_ltp(segment=SEGMENT_CASH, exchange_trading_symbols=tuple(f"NSE_{s}" for s in symbols))`, raises
    `ValueError` above 50 symbols, and maps keys back to bare symbols.
  - `quote(symbol) -> dict` calls `get_quote(exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, trading_symbol=symbol)`.
  - `candles(symbol, day) -> list[list]` calls
    `get_historical_candles(exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, groww_symbol=f"NSE-{symbol}",
    start_time=f"{day} 09:15:00", end_time=f"{day} 15:30:00", candle_interval=CANDLE_INTERVAL_MIN_1)["candles"]`.
  - `exchange_token(symbol) -> str` calls
    `str(get_instrument_by_exchange_and_trading_symbol(exchange=EXCHANGE_NSE, trading_symbol=symbol)["exchange_token"])`.
  - `make_feed() -> PricesOnlyFeed` is used by Task 4. `PricesOnlyFeed` has `__slots__ = ("__feed",)`, no
    `__getattr__`, and only `subscribe_ltp(instruments)`, `get_ltp() -> dict` and
    `unsubscribe_ltp(instruments)`.
  - `__slots__ = ("__api",)`. There is no `__getattr__`.
  - Every method translates SDK exceptions (Decision 2): authentication and authorisation errors become
    `TokenRejected()`, and anything else becomes `ProviderUnavailable(type(e).__name__) from None`.
  - `ltp` accepts both documented shapes: `{"NSE_X": float}`, and `{"ltp": float}` when exactly one symbol was
    requested. It ignores keys that were not requested, and values that are not numbers (bool counts as not a
    number).
  - SDK constants (`EXCHANGE_NSE`, `SEGMENT_CASH`, `CANDLE_INTERVAL_MIN_1`) are **module-level** names in
    `groww_client.py`, read from `growwapi.GrowwAPI`.
- Produces: `GrowwProvider(session: GrowwSession, limiter: RateLimiter, clock: Clock)`.
  - It implements `MarketDataProvider`. Each method does the following:
    1. `client = await session.client()`
    2. `await limiter.acquire()`
    3. `await asyncio.to_thread(...)`
  - `get_ltp` splits the list into batches of at most 50.
  - `get_intraday_candles` returns `Bar(t=IST-aware, o, h, l, c, v)`:
    - only for minutes in 09:15 ≤ t < 15:30 of `day`
    - sorted by time
    - with duplicate minutes dropped
    - with rows that have a null price dropped
  - It catches only backend types. `TokenRejected` first calls `session.on_rejected()` and is re-raised as
    `ProviderUnavailable("TokenRejected")`. Anything else that escapes `to_thread` becomes
    `ProviderUnavailable(type(e).__name__) from None`.
  - `interval_minutes != 1` raises `ValueError`.
- Produces: module-level `PROVIDER_LIMIT_PER_MINUTE = 250` in `groww.py`.

- [ ] **Step 1: Write the failing tests.** They use a fake SDK object injected through `PricesOnlyClient(fake_api)` and a `FakeSession` whose `client()` returns it.

```python
async def test_limiter_8_per_second_250_per_minute(): ...        # fake monotonic + recorded sleeps: 9th acquire in 1 s sleeps; 251st in a minute sleeps
async def test_get_ltp_batches_of_50_and_strips_prefix(): ...    # 120 symbols -> 3 SDK calls (50, 50, 20) with "NSE_X"; result keys bare
async def test_candles_parse_ist_and_filter_session(): ...
    # rows ["2026-12-08T09:14:00",...], ["2026-12-08T09:15:00",1,2,0.5,1.5,100,None], dup 09:15, ["2026-12-08T15:30:00",...]
    # -> one Bar at 09:15 IST with o=1 h=2 l=0.5 c=1.5 v=100
async def test_quote_maps_ohlc_and_prev_close(): ...             # last_price 101.5, ohlc open/high/low, day_change 1.5 -> prev_close 100.0; at from last_trade_time ms; no day_change -> ohlc.close
async def test_ltp_single_symbol_shape(): ...                     # SDK returns {"ltp": 149.5} for ["TCS"] -> {"TCS": 149.5}; unrequested keys dropped
async def test_provider_error_hides_message(caplog): ...
    # SDK raises Exception("401 Bearer eyJa.b.c") -> ProviderUnavailable whose str is "Exception"; no "eyJ" in caplog
@pytest.mark.parametrize("exc", ["GrowwAPIAuthenticationException", "GrowwAPIAuthorisationException"])
async def test_auth_exception_drops_session_client(exc): ...     # the SDK raises it -> TokenRejected inside the client -> session.on_rejected called
async def test_not_logged_in_makes_no_sdk_call(): ...            # session.client raises NotLoggedIn -> propagates; fake SDK untouched
```

  Extend `tests/backend/test_provider_safety.py`:

```python
@pytest.mark.parametrize("cls", [MarketDataProvider, FakeProvider, GrowwProvider])
def test_provider_exposes_prices_only(cls): ...                  # existing assertion, now also for GrowwProvider

SDK_STEM = re.compile(r"\b\w*(order|position|holding|margin|portfolio|gtt|oco|smart|profile|fund|ledger)\w*\s*\(", re.I)
SDK_CALLS_ALLOWED = {"get_ltp", "get_quote", "get_historical_candles",
                     "get_instrument_by_exchange_and_trading_symbol", "get_access_token",
                     "subscribe_ltp", "unsubscribe_ltp"}

def test_market_files_call_no_order_or_portfolio_method():
    for p in Path("backend/market").glob("*.py"):
        assert not SDK_STEM.search(p.read_text()), p

def test_groww_client_calls_only_allowlisted_sdk_methods():
    # AST: every attribute called on self.__api / self.__feed (mangled or not) and on GrowwAPI is in SDK_CALLS_ALLOWED
    ...

def test_sdk_reachable_only_through_groww_client():
    for p in Path("backend").rglob("*.py"):
        if p.name == "groww_client.py":
            continue
        text = p.read_text()
        assert not re.search(r"^\s*(import|from)\s+growwapi", text, re.M), p
        assert not re.search(r"\bGroww(API|Feed)\b|_PricesOnly(Client|Feed)__", text), p

@pytest.mark.parametrize("cls,allowed", [
    (PricesOnlyClient, {"login", "ltp", "quote", "candles", "exchange_token", "make_feed"}),
    (PricesOnlyFeed, {"subscribe_ltp", "get_ltp", "unsubscribe_ltp"})])
def test_wrappers_expose_allowlist_only(cls, allowed):
    assert {n for n in dir(cls) if not n.startswith("_")} == allowed
    assert not hasattr(cls, "__getattr__")
```

- [ ] **Step 2: Run them and see them fail.** Run `uv run pytest tests/backend/test_limiter.py tests/backend/test_groww_provider.py tests/backend/test_provider_safety.py -q`. Expected: ImportError.
- [ ] **Step 3: Implement.** Import `growwapi` only in `groww_client.py`.
- [ ] **Step 4: Run them and see them pass.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(market): GrowwProvider behind a prices-only SDK wrapper and a shared rate limiter`.

---

### Task 4: LiveFeed (the Groww live feed in polling mode)

**Files:**
- Create: `backend/market/groww_feed.py`
- Test: `tests/backend/test_groww_feed.py`

**Interfaces:**
- Consumes: `GrowwSession.client()`, `PricesOnlyClient.exchange_token()`, `PricesOnlyClient.make_feed() -> PricesOnlyFeed`, `RateLimiter`.
- Produces: `LiveFeed(session, limiter, clock, symbols: Callable[[], list[str]])`.
  - **Constants:**
    - `FRESH = timedelta(seconds=10)`
    - `BACKOFF = (1, 2, 4, 8, 15)` minutes
    - `MAX_SUBSCRIPTIONS = 1000`
  - `async start() -> None`:
    1. Resolves exchange tokens for `symbols()`, one limiter slot each. They are cached per symbol across
       rebuilds.
    2. Builds the feed and calls `subscribe_ltp([{"exchange": "NSE", "segment": "CASH",
       "exchange_token": tok}, …])` in `to_thread`.
    3. Raises `ValueError` above 1000 symbols.
  - `async snapshot() -> dict[str, tuple[float, dt.datetime]]`:
    - Reads `feed.get_ltp()` in `to_thread` and maps `ltp.NSE.CASH[token] -> (ltp, IST time from tsInMillis)`.
      `tsInMillis` and `ltp` may be int or float (real payloads send `1746174479582.0`); bool and None are
      rejected.
    - Returns only symbols whose time is at most `FRESH` old by `clock.now()` and newer than the last value
      returned for that symbol.
    - A malformed or partial payload yields only the well-formed entries.
    - Any exception marks the feed broken and returns `{}`.
  - `async maintain(market_open: bool) -> None`:
    - If the feed is running and `set(symbols())` differs from the subscribed set, it subscribes the additions
      (resolving their tokens) and unsubscribes the removals.
    - During market hours, when the feed is broken, never started, or delivered nothing fresh for the current
      backoff step, it rebuilds: `unsubscribe_ltp` (in `to_thread` under `asyncio.wait_for(…, 10)`), drop the
      feed object, `start()`. The steps follow `BACKOFF`, and reset to the first after fresh data.
    - Failures are logged as a type name only. At most one feed object is alive at a time.
  - `async stop() -> None` unsubscribes (best effort) and drops the feed. It is used by the kill switch and at
    shutdown.
  - `connected -> bool`, `last_data_at -> dt.datetime | None`, and
    `status() -> {"connected": bool, "last_data_at": iso | None}`, which `ExchangeService.feed_status` reports.

- [ ] **Step 1: Write the failing tests.** They use a fake feed object with scripted `get_ltp()` payloads.

```python
async def test_start_subscribes_with_string_exchange_tokens(): ...  # tokens 2885 (int) -> "2885"; one limiter acquire per symbol
async def test_snapshot_maps_tokens_and_drops_old_or_repeated(): ...
    # payload {"ltp":{"NSE":{"CASH":{"2885":{"tsInMillis":<now-2s as float>,"ltp":1419.1},"11536":{"tsInMillis":<now-30s>,"ltp":3900}}}}}
    # -> {"RELIANCE": (1419.1, t)}; same payload again -> {}
async def test_malformed_payload_keeps_good_entries(): ...         # missing "ltp" key / non-numeric ltp entries skipped
async def test_exception_marks_broken_and_rebuilds_with_backoff(): ...  # rebuilds at +1, +3, +7, +15, +30 min during a 30-minute outage; 5 feeds built, never two alive
async def test_universe_change_resubscribes_within_one_step(): ...      # symbols() gains X and loses Y -> subscribe [X], unsubscribe [Y]
async def test_stop_unsubscribes_and_drops(): ...
async def test_refuses_more_than_1000_symbols(): ...
```

- [ ] **Step 2: Run them and see them fail.** Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and see them pass.** Run `uv run pytest tests/backend/test_groww_feed.py -q -W error`.
- [ ] **Step 5: Commit** with the message `feat(market): Groww live feed in polling mode with self-rebuild`.

---

### Task 5: Price sources, FeedLoop, "Prices delayed", feed health

**Files:**
- Create: `backend/market/sources.py`
- Modify: `backend/feed.py`, `backend/service.py`, `backend/events.py`, `backend/api/app.py` (`/health`). There is no route change for `GET /market` (`backend/api/orders.py`): it returns `service.market()`, which gains `"delayed"`.
- Modify tests: `tests/backend/api_stubs.py` (StubService gains `delayed(now)`, `market()["delayed"]`, `feed_status()` keys `delayed`, `login`, `provider`), `tests/backend/test_api_learner.py` (`test_health_no_auth` expects the reduced `/health`)
- Test: `tests/backend/test_sources.py`, `tests/db/test_feed_groww.py`; existing `tests/db/test_feed.py` and `tests/db/test_end_to_end.py` pass **unchanged**

**Interfaces:**
- Produces: `PriceSource` Protocol with `async prices(now: dt.datetime, universe: list[str], hot: set[str], apply: Callable[[str, float], Awaitable[None]]) -> None`, `async maintain(now, market_open: bool, enabled: bool) -> None` and `async close() -> None`.
  - `prices` calls `apply(symbol, ltp)` for each price **as soon as it has it**, live prices first and then
    each poll batch. So a poll failure (raised after the live part was applied) loses nothing. `FeedLoop`
    passes `apply = lambda s, p: service.on_tick(s, p, clock.now())`. Feed timestamps are not passed on:
    every tick is stamped with `clock.now()`, as in Plan 2.
  - `PollAll(provider, on_request)` is the fake. It polls the whole universe every call in batches of 50,
    exactly as `FeedLoop._tick` does today. `maintain` does nothing.
  - `GrowwPrices(live: LiveFeed | None, provider: GrowwProvider)`:
    - **Constants:** `HOT_EVERY = timedelta(seconds=3)`, `COLD_EVERY = timedelta(seconds=30)`.
    - `prices` merges `live.snapshot()` with a batch-LTP poll of every universe symbol that the snapshot did
      not deliver and that is due:
      - due when hot and not polled for 3 s
      - or when cold and not polled for 30 s
    - It records each symbol's last poll time.
    - A poll failure (`ProviderUnavailable`) is raised after the live part was applied, so `FeedLoop` logs it.
    - `maintain(now, market_open, enabled)` calls `live.maintain(market_open)` when enabled, and
      `live.stop()` once when the feed is switched off (kill switch, Decision 14).
- Modify `FeedLoop(service, provider, clock, tick_seconds, source: PriceSource | None = None)`. The signature
  is kept, so the existing tests run unchanged; `source` defaults to `PollAll(provider, service.note_request)`.
  - `_tick` calls `source.prices(now, universe, service.hot_symbols(), apply)`.
  - `source.maintain(now, session.is_open(now), settings.feed_enabled)` runs every step that is not catching
    up.
  - The rest of `run_once` is unchanged: catch-up retry, `on_time`, prune and the 30 s save.
  - The FakeProvider path keeps today's behaviour through `PollAll`.
- Modify `ExchangeService(…, provider_name: str = "fake", request_limit: int | None = None, login_status: Callable[[], dict] | None = None, request_counter: Callable[[], int] | None = None)`:
  - `feed_status()["requests_last_minute"]` is `request_counter()` when it is given, and otherwise today's
    `note_request` count. For Groww it is `limiter.used_last_minute()`, which sees every Groww data call
    exactly once. The existing `note_request` calls stay as they are, and are simply not reported then.
  - `hot_symbols() -> set[str]` is today's `_catch_up_symbols`, as a set (open-order and position symbols).
    `_catch_up_symbols` calls it.
  - `delayed(now) -> bool` follows Decision 5. It is true when:
    - the market is open, the feed is enabled and the service is not catching up
    - and either `last_tick_at` is missing or older than 60 s, or `login_status` says not logged in
  - `async check_delayed() -> None` computes the flag and, on a change, calls `hub.publish_feed(flag)` and logs
    one line. `FeedLoop.run_once` calls it each step.
  - `feed_status()` (admin only) reports:
    - `provider` (the provider name)
    - `request_limit_per_minute`
    - `delayed`
    - `login`, from `login_status()` or `None`
    - `live`, from `live_status()` or `None`: `{"connected": bool, "last_data_at": iso | None}` (another
      optional constructor argument, `live_status: Callable[[], dict] | None = None`)
  - `market()` adds `"delayed"`.
- Modify `Hub.publish_feed(delayed: bool)`: sends `{"type": "feed", "delayed": delayed}` to every
  subscription, with the same timeout and serialisation as `publish_price`.
- `/health` becomes `{"status", "db", "catching_up", "delayed", "provider", "calendar_warning"}`, with no
  login or request details (Decision 5). Its `status` is `"degraded"` when the db is down, catching up, or
  delayed. `ExchangeService.provider_name` is a public property.

- [ ] **Step 1: Write the failing tests**

```python
async def test_silent_symbols_fall_back_hot_3s_cold_30s(): ...
    # universe A,B,C,D; live delivers A only; hot={B}; ManualClock steps of 1 s for 31 s
    # provider.get_ltp calls: B at t=0,3,6,...; C,D at t=0 and t=30 only; A never polled
async def test_poll_respects_limiter(): ...       # 120-symbol universe, all cold, no live: per-minute calls <= 250 under a real RateLimiter with fake time
async def test_poll_failure_keeps_live_prices(): ...          # live A applied via apply(); poll raises; A was applied, error re-raised
async def test_switch_off_stops_live_feed_and_polls(): ...     # maintain(enabled=False) -> live.stop() once; no prices() call from FeedLoop
async def test_health_is_reduced_and_public(): ...             # TestClient on create_app with StubService: no "login"/"requests_last_minute" in /health
async def test_pollall_matches_old_tick_behaviour(): ...   # 100 symbols -> 2 get_ltp calls per step (existing test_feed passes unchanged in spirit)
async def test_delayed_flag_and_ws_event(svc, clock, hub): ...
    # market open, tick at 10:00:00; 10:00:59 delayed False; 10:01:01 delayed True and one {"type":"feed","delayed":True} sent;
    # tick at 10:01:05 -> False and one event; feed disabled -> False
async def test_delayed_when_not_logged_in(svc, clock, hub): ...         # login_status -> {"logged_in": False, ...} -> delayed True
async def test_feed_status_reports_groww_fields(svc, clock, hub): ...    # provider "groww", request_limit_per_minute 250, login and live dicts present, requests_last_minute from request_counter
async def test_stale_symbol_rejects_market_order_pending_limit_waits(svc, clock, hub): ...
    # place LIMIT at 10:00 (fresh); no ticks for 61 s; new MARKET -> REJECTED "Price not live right now"; the LIMIT is still OPEN
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Keep `PROVIDER_NAME` out. The provider name comes in through the constructor.
- [ ] **Step 4: Run all tests.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(feed): live+fallback price sources, prices-delayed signal, groww feed health`.

---

### Task 6: Storage client and the day saver

**Files:**
- Create: `backend/storage.py`, `backend/daysaver.py`
- Modify: `backend/db/store.py`
- Test: `tests/backend/test_storage.py`, `tests/db/test_daysaver.py`

**Interfaces:**
- Produces: `StorageClient(base_url: str, secret_key: SecretStr, client: httpx2.AsyncClient | None = None)`.
  - It follows the conventions of `SupabaseAdmin`:
    - the key goes in the `apikey` header only
    - a timeout of 10 s
    - a failure raises `StorageError(status, "Supabase storage call failed")`, and nothing logs a body or the key
  - `BUCKET = "stock-days"`.
  - `async ensure_bucket() -> None` sends `POST /storage/v1/bucket` with
    `{"id": BUCKET, "name": BUCKET, "public": False}`. A 200, or a 400/409 whose body says it already exists,
    is success.
  - `async upload(path: str, data: bytes) -> None` sends `POST /storage/v1/object/{BUCKET}/{path}` with
    `content-type: application/gzip` and `x-upsert: true`.
- Produces in `store`:
  - `async pending_stock_days(conn, since: date, until: date) -> list[tuple[str, date]]`:
    - selects distinct `(symbol, (filled_at at time zone 'Asia/Kolkata')::date)` from `fills`, for days within
      `[since, until]`
    - leaves out pairs already in `stock_days`
    - orders by day, then symbol
  - `async insert_stock_day(conn, symbol, day, storage_path, bars, at) -> None`, as
    `insert … on conflict (symbol, day) do nothing`.
- Produces: `DaySaver(db, provider, storage, clock, sessions: SessionClock, enabled: Callable[[], bool])`.
  - `pending_today -> bool`: True from 15:45 on a trading day while today's pairs are not all saved.
    `DailyJobs` uses it to keep the Mac awake past 16:00 (Decision 10).
  - **Constants:**
    - `SAVE_FROM = time(15, 45)`
    - `RUN_EVERY = timedelta(minutes=5)`
    - `PER_RUN = 20`
    - `GIVE_UP_AFTER_DAYS = 85`
  - `async run_once() -> int` returns the number of files saved:
    1. Returns 0 if the last run was less than `RUN_EVERY` ago, or `enabled()` is False (kill switch).
    2. Before the first upload, calls `storage.ensure_bucket()` unless it has already succeeded once. If it
       fails, logs the type name and returns 0.
    3. `until` is today if now ≥ 15:45 on a trading day, else yesterday. `since` is today − 85 days.
    4. For up to `PER_RUN` pending pairs, it does the following:
       1. `provider.get_intraday_candles(symbol, day)`
       2. If there are no bars, it skips the pair.
       3. Builds the payload as
          `gzip.compress(json.dumps({"symbol", "day", "interval": 1, "bars": [{"t", "o", "h", "l", "c", "v"}]}).encode())`.
       4. Uploads it to `f"{day:%Y/%m/%d}/{symbol}.json.gz"`.
       5. Inserts the row with `storage_path=f"stock-days/{day:%Y/%m/%d}/{symbol}.json.gz"`.
    5. A pair older than 85 days is never fetched, and is logged once per process.
    6. One failing pair is logged (type name) and does not stop the others.
    7. A `NotLoggedIn` ends the run early.

- [ ] **Step 1: Write the failing tests.** `test_storage` uses an `httpx2.MockTransport`. `test_daysaver` uses the DB, with a fake provider and a fake storage that records uploads.

```python
async def test_ensure_bucket_private_and_tolerates_exists(): ...  # body public False; 409 "already exists" ok; 500 -> StorageError without body text
async def test_upload_path_headers_and_no_key_leak(): ...         # apikey header only; x-upsert true; error str has no key
async def test_saves_each_traded_symbol_day_once(svc, clock, hub): ...
    # fills for TCS by two users and INFY on 2026-12-08 -> 2 uploads "2026/12/08/TCS.json.gz", ".../INFY.json.gz";
    # gunzip -> bars match provider; stock_days rows with storage_path "stock-days/2026/12/08/TCS.json.gz", bars=375
async def test_not_before_1545_for_today(svc, clock, hub): ...                 # 15:44 -> 0; 15:45 -> saves
async def test_backfills_earlier_day_and_is_idempotent(svc, clock, hub): ...   # fills on 12-04 (Fri), run at 12-08 09:00 -> saved; second run (after 5 min) -> 0 uploads
async def test_upload_failure_writes_no_row(svc, clock, hub): ...              # storage raises once -> no row; next run saves it
async def test_empty_candles_not_saved(svc, clock, hub): ...
async def test_bucket_ensured_lazily_after_startup_failure(conn, clock): ...  # ensure_bucket fails once -> run returns 0; next run creates bucket then uploads
async def test_disabled_feed_saves_nothing(conn, clock): ...                  # enabled() False -> no provider or storage call
async def test_fill_date_is_ist(svc, clock, hub): ...                          # filled_at 2026-12-08 23:30 UTC belongs to 2026-12-09 IST
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(backend): 15:45 day saver to the private stock-days bucket`.

---

### Task 7: DailyJobs (keep-awake, tunnel watcher, log rotation, login schedule) and main wiring

**Files:**
- Create: `backend/jobs.py`, `backend/ops/__init__.py`, `backend/ops/keepawake.py`, `backend/ops/tunnel.py`
- Modify: `backend/main.py`
- Test: `tests/backend/test_keepawake.py`, `tests/backend/test_tunnel.py`, `tests/backend/test_jobs.py`, `tests/backend/test_main.py` (add)

**Interfaces:**
- Produces: `KeepAwake(spawn=lambda args: subprocess.Popen(args), pid=os.getpid)`.
  - `WINDOW = (time(8, 25), time(16, 0))`, `LATEST = time(16, 30)`.
  - `set(wanted: bool) -> None`:
    - wanted with no live process: starts `["/usr/bin/caffeinate", "-i", "-w", str(pid())]`
    - not wanted with a live process: `terminate()`, then `wait(5)`
    - wanted with a dead process: starts it again
  - `close()` stops the process.
- Produces: `read_quicktunnel(client: httpx2.AsyncClient, metrics_url: str) -> str | None`:
  - `GET {metrics_url}/quicktunnel` with a 3 s timeout
  - returns `"https://" + hostname` only when the hostname matches `^[a-z0-9-]+\.trycloudflare\.com$`
  - returns None on any error or a bad value
- Produces: `DailyJobs(clock, sessions, *, groww: GrowwSession | None, saver: DaySaver | None, awake: KeepAwake, endpoint_writer: Callable[[str], Awaitable[None]] | None, tunnel_reader: Callable[[], Awaitable[str | None]] | None, plain_logs: list[Path])`.
  - `async run_once() -> None` runs every step, with each step's failure logged (type name) and isolated:
    1. If `groww` is set, the feed is enabled and `groww.due(now)`: `await groww.ensure_login()`.
    2. If `saver` is set: `await saver.run_once()`.
    3. `awake.set(trading day and (WINDOW[0] <= now.time() < WINDOW[1] or (saver is not None and saver.pending_today and now.time() < LATEST)))`.
    4. Every 30 s, if `tunnel_reader` is set: read the address, and when it differs from the last one written,
       `await endpoint_writer(url)` and remember it. A failed write is retried next time.
    5. Once per date, after 00:05: `rotate_plain(p, keep=7, day=yesterday)` for each plain log. After a
       restart on the same date it runs again, and `rotate_plain` appends, so nothing is lost.
  - `async run_forever(stop, every=5.0)`, with the same shape as `FeedLoop.run_forever`.
- Modify `main()`: `settings = Settings(); setup_logging(settings); uvicorn.run(build_app(settings),
  host=HOST, port=PORT, log_config=None)`. It drops `basicConfig`. `setup_logging` is never called from
  `build_app`, so tests write no files.
- Modify `build_app`:
  - With `FEED=fake`: today's wiring plus `DailyJobs(groww=None, saver=None, …)`.
  - With `FEED=groww`:
    - `GrowwSession`
    - `RateLimiter(8, 250)`
    - `GrowwProvider(session, limiter, clock)`
    - `LiveFeed(symbols=lambda: service.settings.universe)`
    - `GrowwPrices`, and `FeedLoop(..., tick_seconds=settings.groww_tick_seconds, source=prices)`
    - `ExchangeService(provider_name="groww", request_limit=250, login_status=session.status, live_status=live.status, request_counter=limiter.used_last_minute)`. `GrowwSession` gets `enabled=lambda: service.settings.feed_enabled`, and so does `DaySaver`.
    - `StorageClient`
    - `DaySaver`
  - The lifespan order is:
    1. `require(...)`
    2. `db.open`
    3. `storage.ensure_bucket()` (groww; a failure is logged, never fatal)
    4. `service.start()`
    5. the endpoint: `PUBLIC_URL` once, or else the tunnel watcher. Neither runs when `DEV_CLOCK_START` is set
       (Decision 13).
    6. `live.start()` as a background attempt, only when the feed is enabled (a failure is logged, and the
       fallback and `maintain` cover it)
    7. the feed and jobs tasks
  - On shutdown: stop both tasks, save as today, `source.close()` (stops the live feed), `awake.close()`,
    close the clients.

- [ ] **Step 1: Write the failing tests**

```python
def test_keepawake_starts_caffeinate_with_backend_pid_and_stops(): ...  # fake spawn records args ["/usr/bin/caffeinate","-i","-w","4242"]; set(False) terminates; set(True) after crash respawns
async def test_read_quicktunnel_accepts_only_trycloudflare(): ...       # {"hostname":"abc-def.trycloudflare.com"} -> "https://abc-def.trycloudflare.com"; "evil.com" -> None; 500 -> None
async def test_jobs_awake_window_on_trading_days_only(): ...            # 08:24 False, 08:25 True, 15:59 True, 16:00 False; saver.pending_today at 16:10 True, 16:30 False; Saturday 10:00 False
async def test_jobs_writes_endpoint_only_on_change_and_retries_failure(): ...
async def test_jobs_login_when_due_and_isolates_failures(): ...         # saver raising does not stop awake/tunnel steps
async def test_jobs_rotates_plain_logs_once_per_day(tmp_path): ...      # two DailyJobs on the same date (a restart) keep the first copy's content
async def test_kill_switch_stops_all_groww_use(): ...                  # feed_enabled False over a ManualClock day 06:00-18:00 with jobs + FeedLoop(GrowwPrices): fake SDK sees zero login/subscribe/ltp/candles calls, fake storage zero uploads; switching on at 10:00 resumes
def test_no_endpoint_with_dev_clock(monkeypatch): ...                  # DEV_CLOCK_START set -> endpoint writer and tunnel watcher never called
def test_main_runs_uvicorn_without_its_log_config(monkeypatch): ...    # monkeypatch uvicorn.run and setup_logging; log_config=None passed
def test_build_app_groww_wires_prices_only_provider(monkeypatch): ...   # FEED=groww, nothing started: app.state.service.provider_name == "groww" and isinstance(app.state.service._provider, GrowwProvider); no network touched
async def test_groww_requests_counted_once_per_call(): ...             # RateLimiter + GrowwProvider with a fake client: one 50-symbol get_ltp + one candles call -> limiter.used_last_minute() == 2
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped.
- [ ] **Step 5: Commit** with the message `feat(backend): daily jobs (login, day saver, caffeinate, tunnel address, log rotation) and groww wiring`.

---

### Task 8: launchd services, installer, runbook

**Files:**
- Create: `ops/launchd/com.traderapp.backend.plist.in`, `ops/launchd/com.traderapp.tunnel.plist.in`, `ops/install_services.py`
- Modify: `backend/README.md`, `.gitignore` (nothing new expected; confirm logs are outside the repo)
- Test: `tests/backend/test_install_services.py`

**Interfaces:**
- **Templates.** They use `string.Template` placeholders `$REPO`, `$UV`, `$CLOUDFLARED`, `$LOG_DIR` and
  `$HOME`, and nothing else.
  - **Backend agent:**
    - `Label com.traderapp.backend`
    - `ProgramArguments [$UV, run, --frozen, python, -m, backend.main]`
    - `WorkingDirectory $REPO`
    - `RunAtLoad true`
    - `KeepAlive true`
    - `ThrottleInterval 30`
    - `ProcessType Interactive`
    - `EnvironmentVariables {PATH: /usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin, PYTHONUNBUFFERED: 1}`
    - `StandardOutPath` and `StandardErrorPath` set to `$LOG_DIR/launchd-backend.log`
  - **Tunnel agent:**
    - `Label com.traderapp.tunnel`
    - `ProgramArguments [$CLOUDFLARED, tunnel, --no-autoupdate, --metrics, 127.0.0.1:20241, --url, http://127.0.0.1:8000]`
    - `RunAtLoad true`
    - `KeepAlive true`
    - `ThrottleInterval 30`
    - output to `$LOG_DIR/tunnel.log`
- Produces: `ops/install_services.py`. It is run as `uv run python ops/install_services.py [--dry-run] [--uninstall]`.
  - `render(name, values) -> bytes`:
    - substitutes the placeholders
    - parses the result with `plistlib.loads` as validation
    - raises on any `$` left over
  - `find_tools() -> dict` finds `uv` and `cloudflared` through `shutil.which` (falling back to
    `/opt/homebrew/bin`). If one is missing it exits with a message naming `brew install cloudflared`.
  - `check_repo(repo: Path, home: Path) -> None` exits non-zero with a message pointing at the runbook when
    `repo` is under `home/"Desktop"`, `home/"Documents"` or `home/"Downloads"` (Decision 15).
  - `$LOG_DIR` comes from `Settings()` loaded in the repo (`settings.log_dir`), the same value the backend
    uses for `backend.log` and for the plain logs it rotates. The installer also refuses when `.env` loads
    with `DEV_CLOCK_START` set.
  - **Install:**
    1. Writes to `~/Library/LaunchAgents/<label>.plist` with mode 0o644.
    2. Creates `LOG_DIR` with mode 0o700.
    3. Runs `launchctl bootout gui/<uid>/<label>`, ignoring a failure, then waits (up to 30 s, polling every
       1 s) until `launchctl print gui/<uid>/<label>` fails, meaning it is unloaded.
    4. Runs `launchctl bootstrap gui/<uid> <plist>`, retrying up to 3 times 2 s apart on failure.
    5. Prints `launchctl print gui/<uid>/<label>`'s state line, and exits non-zero if the service is not
       loaded.
  - `--dry-run` prints the rendered plists and runs nothing.
  - `--uninstall` boots out both agents and removes the plist files.
  - `run` is injectable for the tests.
- **`backend/README.md` new sections:**
  0. **Deploy checkout (owner, once).** macOS privacy protection blocks launchd agents from `~/Desktop`:
     - `git clone ~/Desktop/Trader-App ~/TraderApp`, then `cd ~/TraderApp && uv sync --frozen`.
     - Copy `.env` across yourself.
     - Run the migrations and the services from there.
     - To update later: `git -C ~/TraderApp pull`, then
       `launchctl kickstart -k gui/$(id -u)/com.traderapp.backend`.
  1. **Groww (owner, once).** These steps follow §16, with no secrets in chat:
     - Subscribe to the live-data plan.
     - On the Trade API page, generate the **TOTP token** and **TOTP secret**.
     - Store each one with
       `security add-generic-password -U -s trader-app.groww -a totp_token -w` and
       `… -a totp_secret -w`. With `-w` given last and no value, `security` prompts, so the secret never sits
       in shell history.
     - Check with `security find-generic-password -s trader-app.groww -a totp_token` (no `-w`, so it prints
       metadata only).
     - Set `FEED=groww` in `.env`.
     - If the Mac is ever suspected compromised: revoke the TOTP pair on Groww first, then
       `security delete-generic-password …`.
     - Note: any program running as your user can read these two items without a prompt. Lock the Mac when
       away. If Groww offers IP restriction or a data-only scope, turn it on (spec §7).
  2. **What happens each day:**
     - The 08:25 keep-awake starts.
     - 08:45 login. On failure it retries every 5 min, and the admin feed screen shows "Price feed not logged in".
     - Live feed, with batch-LTP fallback.
     - "Prices delayed" means no price for 60 s.
     - 15:45 day saver.
     - 16:00 the Mac is allowed to sleep (up to 16:30 if the day saver is still busy).
     - The optional `sudo pmset repeat wake MTWRF 08:30:00` wakes a sleeping Mac. The rule is "wake time ≥
       08:25".
     - A closed lid on battery still sleeps.
     - The Mac must stay logged in. After a reboot, log in before 08:25.
  3. **Services:**
     - `brew install cloudflared` (owner).
     - `uv run python ops/install_services.py --dry-run`, then without `--dry-run`.
     - Where the logs are (`~/Library/Logs/TraderApp`, 14 days of backend logs, 7 of the plain logs).
     - `launchctl kickstart -k gui/$(id -u)/com.traderapp.backend` to restart.
     - `--uninstall`.
  4. **Public address:** every tunnel restart gets a new `*.trycloudflare.com` address, and the backend writes
     it to `backend_endpoint` within 30 s. `WEB_ORIGIN` must be the Vercel site.
  5. **First live check.** This is the manual smoke test the owner runs on the first trading day:
     - `/health` shows `provider = "groww"` and `delayed = false` after 09:16
     - the admin feed screen (`GET /admin/feed`) shows `login.logged_in = true` and `live.connected = true`,
       and `requests_last_minute` stays under 250
     - after 15:50, a `stock_days` row exists for each traded symbol

- [ ] **Step 1: Write the failing tests**

```python
def test_render_backend_plist_valid_and_complete(tmp_path): ...  # plistlib parses; ProgramArguments == [uv,"run","--frozen","python","-m","backend.main"]; KeepAlive True; no "$"
def test_render_tunnel_plist_metrics_and_url(): ...               # contains "--metrics","127.0.0.1:20241","--url","http://127.0.0.1:8000"
def test_templates_hold_no_secret_or_env_values(): ...            # template text has no "sb_secret", "postgres", "totp", "DATABASE_URL"
def test_install_bootstraps_and_uninstall_boots_out(tmp_path): ...# fake run records launchctl calls; files written 0o644 under a tmp LaunchAgents dir
def test_dry_run_runs_nothing(tmp_path, capsys): ...
def test_missing_cloudflared_names_brew(monkeypatch): ...
def test_refuses_repo_under_desktop(tmp_path): ...                # check_repo(tmp_path/"Desktop"/"x", home=tmp_path) exits non-zero
def test_bootstrap_retries_and_fails_loudly(tmp_path): ...        # fake run: bootstrap fails twice then works -> ok; print shows unloaded -> exit non-zero
def test_log_dir_from_settings_in_both_plists(tmp_path): ...
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement** the templates, the installer and the README sections.
- [ ] **Step 4: Run all tests.** Run `uv run pytest -q -W error`. Expected: all pass, 0 skipped. Also run `uv run python ops/install_services.py --dry-run`. Expected: two valid plists are printed and nothing is installed.
- [ ] **Step 5: Commit** with the message `feat(ops): launchd agents for backend and quick tunnel, installer, runbook`.

---

## Out of scope (later plans)

- Web app: the "Prices delayed" banner, "Practice exchange offline", reading `backend_endpoint`, and the trade
  review screen that reads saved days. That is Plan 4. A backend route to serve a saved day to its traders
  comes with that screen.
- The current minute on the chart (spec §7) is built in the browser from WebSocket prices (Plan 4). The
  backend serves finished minutes, as in Plan 2 Decision 16.
- A named Cloudflare tunnel on a domain. It needs only `PUBLIC_URL`.
- Index values on the live feed (`subscribe_index_value`). The universe is equities only.
- NSE 2027 holidays. They are handled by the side session; the check is set for 2026-12-20.
- Owner decision still open from Plan 2: whether a deleted user's email and name stay in `invites` and
  `audit_log`.
