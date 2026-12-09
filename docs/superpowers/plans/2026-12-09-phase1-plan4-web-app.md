# Phase 1 Plan 4: Web App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the learner and admin website (Next.js, deployed on Vercel). An invited friend opens the link on their phone, sets a password, accepts the disclaimer and picks a practice amount. They then trade in the playground against the Mac backend: watchlist, chart, order form, orders, positions, holdings, and trade detail. The owner runs users, invites, settings and the feed from admin screens.

**Architecture:**
- **Client-side app.** The pages are client components. The browser signs in with supabase-js, using the implicit flow and a session kept in localStorage. There are no auth cookies.
- **Reads.** The browser reads its own rows straight from Supabase; row-level security limits each user to their own data.
- **Money actions and admin.** These all go to the FastAPI backend, with `Authorization: Bearer <access token>`. The backend's address comes from the public `backend_endpoint` row, re-read whenever a call fails.
- **Live data.** One WebSocket per tab, `/ws`, carries live prices and the user's own order, fill, wallet, position, holding and trade events. Those events are merged into a client store.
- **Backend additions.** Two small routes come first: an order preview (estimated charges and the cash needed) and a saved-day reader for the trade detail chart.

**Tech Stack:**
- Next.js, latest stable from `create-next-app`, with App Router, TypeScript (strict) and ESLint. Record the version in `web/README.md`.
- React, @supabase/supabase-js v2, lightweight-charts (TradingView, with its attribution link), and driver.js for the tour.
- Vitest with React Testing Library and jsdom; Playwright for end to end.
- npm, with Node from the Mac (v26). The backend side stays Python 3.14, uv, FastAPI and pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-phase1-design.md`: sections 5, 9, 10 (guided tour only), 11, 12, 13, 14 and 15. Roadmap row 4 is in `docs/superpowers/plans/2026-12-07-phase1-roadmap.md`. **Plan 5 owns** the lessons: the MDX lessons, quiz, glossary and calculator blocks, the path map, and the admin Lessons tab. Plan 4 gives Home a placeholder for them, and the "finish a lesson quiz" step of the spec's end-to-end test arrives with Plan 5.

## Global Constraints

- **Practice only.** No code in `web/` calls any broker. All money-changing actions go to the backend, and the browser never writes to `orders`, `wallets`, `fills`, `positions`, `holdings` or `trades`. Its only table write is to its own `lesson_progress` rows (Plan 5).
- **Login:**
  - Supabase Auth with email and password. Public sign-up is disabled, so there is no sign-up page.
  - Tokens go in the `Authorization` header, never in cookies.
  - CORS on the backend allows only `WEB_ORIGIN`.
- **Secrets:**
  - The browser gets only `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`, the `sb_publishable_...` key, which is public by design.
  - The secret key, `DATABASE_URL`, Groww keys and tokens never appear in `web/`, the browser, git, logs or chat.
  - Never read `.env` files. Never connect to `DATABASE_URL` from tests.
- **Disclaimer line on every page:** `Practice money · education only · not advice` (spec §12).
- **Money format:**
  - Indian grouping with the rupee sign, e.g. `₹1,00,000.00`, using `Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR'})`. Whole-rupee amounts such as presets and limits show no decimals: `₹50,000`.
  - Prices respect the ₹0.05 tick, and quantity is a whole number of at least 1.
- **Times** are shown in IST (`Asia/Kolkata`) whatever the device's time zone.
- **Wallet amounts** (spec §9):
  - Presets ₹50,000 / ₹1,00,000 / ₹5,00,000 / ₹10,00,000, or a custom amount between ₹10,000 and ₹1 crore. The actual presets and limits come from `GET /me` → `wallet_limits`; never hard-code them.
  - Hint text, exactly: `Pick the amount you would really trade.`
- **Exact copy:**
  - Offline (spec §14): `Practice exchange offline. Lessons still work.`
  - Delayed (spec §7): `Prices delayed`.
  - Market closed (spec §12): `Market closed` plus the next open time in IST.
  - Catch-up fill note: the backend's `note` text, shown as given.
- **Backend refusals** arrive as `{"detail": "<message>"}`. Show `detail` as given and never invent a reason. A 422 with no detail shows `Something was not valid. Check the form.`
- **No tips or advice** anywhere: no "buy this", no profit leaderboards.
- **Chart:** TradingView Lightweight Charts, with its attribution link visible on every chart.
- **No new database tables** in this plan. The watchlist lives in localStorage.
- **Git:**
  - Branch `phase1-plan4-web` in the main checkout (no worktree).
  - Commit as the repo-local identity. Never add AI or co-author trailers. Never `git add -A`; add files by path.
  - Leave `.agents/`, `.claude/`, `.idea/` and `skills-lock.json` untracked.
- **Tests:**
  - Python: `uv run pytest -q -W error` stays green.
  - Web: `npm --prefix web run check`, which runs lint, typecheck and vitest, stays green; `npm --prefix web run e2e` runs Playwright.

## Review Focus

1. **The backend address changes mid-session** when the quick tunnel restarts. A failed API call or WebSocket must re-read `backend_endpoint` and retry once (API) or reconnect (socket) before showing the offline banner. Tested in Task 3.
2. **The access token expires while the app is open.** The WebSocket closes with code 4401 at the token's expiry, and the API can answer 401. Both must refresh the Supabase session once and retry or reconnect silently; only a failed refresh sends the user to `/login`. Tested in Task 3.
3. **Double tap, or a retry after a timeout, on "Place practice order".** One form submission keeps one `client_order_id` across its retries, and the button is disabled while the request is in flight. A 200 (an idempotent repeat) shows the same order and never a second one. Tested in Task 6.
4. **An invite link that expired or was already used.** `/welcome` arrives with `#error_code=otp_expired` (or another error) and no session. It must show `This invite link has expired or was already used. Ask the admin for a new one.` and never a blank page or a password form. Tested in Task 4.
5. **An account disabled or removed while signed in.** An API 403 or WebSocket close 4403 must sign out and show the backend's reason (`Account disabled` / `Account not set up` / `Account removed`) on `/login`, and must not retry in a loop. Tested in Task 3 (client) and Task 4 (page).

---

## File Structure

```
backend/api/orders.py            + POST /orders/preview, GET /days/{symbol}/{day}      (Task 1)
backend/service.py               + preview(), saved_day()                              (Task 1)
backend/storage.py               + StorageClient.download()                            (Task 1)
backend/exchange/exchange.py     + Exchange.preview() (read-only use of _validate)     (Task 1)
tests/backend/test_api_preview_days.py                                                 (Task 1)

web/                             Next.js app (created by create-next-app in Task 2)
  package.json, next.config.ts, vitest.config.ts, playwright.config.ts, .env.example
  README.md                      run, test and Vercel deploy runbook                   (Tasks 2, 13)
  src/lib/env.ts                 public env reading                                    (Task 2)
  src/lib/format.ts              inr(), inrWhole(), istTime(), istDateTime()           (Task 2)
  src/lib/supabase.ts            the one browser client                                (Task 2)
  src/lib/types.ts               Order, Fill, Wallet, Position, Holding, Trade, Me …   (Task 3)
  src/lib/endpoint.ts            backend address discovery                             (Task 3)
  src/lib/api.ts                 apiFetch(), ApiError, typed calls                     (Task 3)
  src/lib/live.ts                LiveSocket (WS client)                                (Task 3)
  src/lib/session.tsx            SessionProvider, useSession(), useMe(), step guard   (Task 4)
  src/lib/book.ts                pure P&L / merge functions                            (Task 5)
  src/lib/store.tsx              PlaygroundProvider: rows + events + prices            (Task 5)
  src/lib/watch.ts               watch-set and localStorage watchlist                  (Task 5)
  src/lib/orderForm.ts           pure form validation + request building               (Task 6)
  src/lib/whyFilled.ts           "why it filled here" text                             (Task 8)
  src/app/layout.tsx             root layout + DisclaimerFooter                        (Task 2)
  src/app/login/page.tsx, welcome/page.tsx, disclaimer/page.tsx, start/page.tsx        (Task 4)
  src/app/profile/page.tsx                                                             (Task 4)
  src/app/page.tsx               Home                                                  (Task 9)
  src/app/play/page.tsx          Playground                                            (Tasks 6, 7)
  src/app/trades/page.tsx, trades/[id]/page.tsx                                        (Task 8)
  src/app/wallet/page.tsx                                                              (Task 9)
  src/app/admin/…                users, invites, settings, feed, audit, outages, corp. (Tasks 11, 12)
  src/components/…               one file per component named in the tasks
  src/test/                      vitest setup, fakes (FakeSocket, fake supabase)
  e2e/                           Playwright specs + mocked backend/Supabase fixtures   (Task 13)
```

---

### Task 1: Backend: order preview and saved-day reader

**Files:**
- Modify: `backend/exchange/exchange.py`, `backend/service.py`, `backend/storage.py`, `backend/api/orders.py`
- Test: `tests/backend/test_api_preview_days.py`, plus a `download` test in `tests/backend/test_storage.py`

**Interfaces:**
- Consumes:
  - `Exchange._validate(...)`, which returns `(reason, blocked, limit, trigger)` (see `exchange.py:~180-266`) and `leg_charges(side, qty, price, rates) -> dict` (with a `total` key).
  - `ExchangeService.place`'s pre-checks for the catching-up state, the unknown symbol and "Choose a practice amount first".
  - `StorageClient` (private `stock-days` bucket); the `stock_days` table (`symbol, day, storage_path, bars`).
- Produces:
  - `POST /orders/preview`. The body is `OrderIn` without `client_order_id`, using a model `PreviewIn` with the same strict fields. The answer is 200 `{"ok": bool, "reason": str | null, "charges": float, "needs": float}`:
    - `charges` is the estimated charges of this leg at the price used for blocking: the limit for LIMIT and SL, the trigger plus the market buffer for SL-M, and LTP plus the market buffer for MARKET, so `needs` matches exactly what `place` would block. For a SELL, the price is the limit for LIMIT and SL, the trigger for SL-M, and LTP for MARKET, with no buffer.
    - `needs` is the blocked cash for a BUY and `0` for a SELL.
    - `reason` is the refusal `place` would give right now: "Market closed", "Not enough free cash", and so on. A refusal is still 200 with `ok: false`, so the form can show it inline. `charges` and `needs` are still filled in whenever the price is known.
    - It mutates nothing, writes no rows and publishes no events.
    - 503 while catching up, as `place` does. 404 "Unknown symbol". 409 "Choose a practice amount first".
  - `GET /days/{symbol}/{day}`, where `day` is `YYYY-MM-DD`. It answers 200 with a list of `{"t","o","h","l","c"}`, the same shape as `/market/{symbol}/candles`:
    - With a `stock_days` row, it reads the gzip object through `StorageClient.download(path) -> bytes` and returns its bars.
    - With no row and `day` equal to today (IST), it returns `service.candles(symbol, today)`.
    - Otherwise it answers 404 `Day not saved`. A symbol not matching `^[A-Z0-9&_-]{1,32}$`, or a malformed day, answers 422.
    - It requires a signed-in user and does not require that the symbol is still in the universe.
  - `ExchangeService.preview(user_id: str, req: dict) -> dict` and `ExchangeService.saved_day(symbol: str, day: dt.date) -> list[dict]`.

- [ ] **Step 1: Write the failing tests** in `tests/backend/test_api_preview_days.py`, using the existing `api_stubs.py` / conftest fixtures that `test_api_learner.py` uses:
  - `test_preview_limit_buy_matches_place_block`: preview a LIMIT BUY of 10 at 100.00 MIS. Assert `ok is True`, `needs == round(10*100 + charges, 2)`, and that `needs` equals the `blocked_cash` of the order that `POST /orders` with the same fields then creates.
  - `test_preview_market_buy_uses_buffer`: with LTP 200.00, a MARKET BUY of 5 gives `needs == round(5*202.0 + charges, 2)`.
  - `test_preview_sell_needs_zero`: with 10 held CNC, preview a LIMIT SELL of 5. Assert `needs == 0` and `charges > 0`.
  - `test_preview_refusal_is_200`: market closed → 200 `{"ok": False, "reason": "Market closed"}`. Not enough cash → `reason == "Not enough free cash"`, and `needs` is still the amount.
  - `test_preview_changes_nothing`: wallet `blocked_cash`, the order count and the published events are unchanged after a preview.
  - `test_preview_catching_up_503`, `test_preview_unknown_symbol_404`, `test_preview_no_wallet_409`.
  - `test_day_from_storage`: a `stock_days` row plus a fake storage returning gzip JSON bars → 200 with those bars.
  - `test_day_today_falls_back_to_candles`.
  - `test_day_not_saved_404`: answers `{"detail": "Day not saved"}`.
  - `test_day_bad_symbol_422`, `test_day_needs_login_401`.
- [ ] **Step 2: Run them to see them fail.** Run `uv run pytest tests/backend/test_api_preview_days.py -q -W error`. Expect it to FAIL: 404 or 405 on the routes.
- [ ] **Step 3: Implement.**
  - Add `Exchange.preview(req: OrderRequest, now) -> tuple[str | None, float, float]`, returning `(reason, charges, needs)`. Reuse `_validate` read-only. When `_validate` refuses before the price is known, return charges and needs of `0.0`; for "Not enough free cash", compute and return them.
  - The service method holds the same lock `place` does, so it reads a consistent state.
  - Add `StorageClient.download(path) -> bytes`, a `GET {base}/storage/v1/object/stock-days/{path}` with the secret key. A non-200 raises `StorageError`. Gunzip and parse the bytes in `saved_day`.
  - Put both routes in `orders.py`.
- [ ] **Step 4: Run them to see them pass.** Run `uv run pytest -q -W error`. Expect all tests to PASS (1188 + new).
- [ ] **Step 5: Commit**
```bash
git add backend/exchange/exchange.py backend/service.py backend/storage.py backend/api/orders.py tests/backend/test_api_preview_days.py tests/backend/test_storage.py
git commit -m "feat(api): order preview (charges and cash needed) and saved-day reader for trade detail"
```

### Task 2: Web scaffold, formatting and the disclaimer footer

**Files:**
- Create: `web/`, using `npx create-next-app@latest web --ts --eslint --app --src-dir --no-tailwind --import-alias "@/*" --use-npm`. Then add `web/vitest.config.ts`, `web/src/test/setup.ts`, `web/playwright.config.ts`, `web/.env.example`, `web/src/lib/env.ts`, `web/src/lib/format.ts`, `web/src/lib/supabase.ts`, `web/src/components/DisclaimerFooter.tsx`, `web/README.md`.
- Modify: `web/src/app/layout.tsx`, `web/package.json` (scripts), `web/next.config.ts`, the root `.gitignore` (add `web/.next`, `web/node_modules`, `web/.env*.local`, `web/test-results`, `web/playwright-report`).
- Test: `web/src/lib/format.test.ts`, `web/src/components/DisclaimerFooter.test.tsx`

**Interfaces:**
- Produces:
  - `inr(n: number) -> string` gives two decimals, e.g. `₹1,00,000.00` and `-₹1,240.50`.
  - `inrWhole(n: number) -> string`, e.g. `₹50,000`.
  - `istTime(iso: string) -> string` gives `HH:mm` in IST.
  - `istDateTime(iso: string) -> string`, e.g. `9 Dec, 15:10 IST`.
  - `env: {supabaseUrl: string, supabaseKey: string, backendUrl: string | null}`. It reads `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` and optional `NEXT_PUBLIC_BACKEND_URL`, which is a dev override of `backend_endpoint`.
  - `supabase` is the single client from `createClient(url, key, {auth: {flowType: 'implicit', detectSessionInUrl: true, persistSession: true, autoRefreshToken: true}})`. It must be implicit because admin-generated invite links return the tokens in the URL hash.
  - `<DisclaimerFooter/>` is rendered by the root layout on every page.
  - npm scripts:
    - `dev` and `build` are as generated.
    - `check` runs `npm run lint && tsc --noEmit && vitest run`.
    - `test` runs `vitest run`.
    - `e2e` runs `playwright test`.
- `next.config.ts` sets the security headers:
  - `Content-Security-Policy` with `default-src 'self'`; `connect-src 'self' <NEXT_PUBLIC_SUPABASE_URL> https://*.trycloudflare.com wss://*.trycloudflare.com` plus `NEXT_PUBLIC_BACKEND_URL` and its `ws(s)` form when set; `img-src 'self' data:`; `frame-ancestors 'none'`.
  - `script-src 'self' 'unsafe-inline'`, the minimum Next needs. Allow `'unsafe-eval'` only in development.
  - `Referrer-Policy: no-referrer`, so tokens in the URL hash are never sent onward, and `X-Content-Type-Options: nosniff`.

- [ ] **Step 1: Scaffold.** Run the create-next-app command above, then `npm --prefix web i @supabase/supabase-js lightweight-charts driver.js` and `npm --prefix web i -D vitest @vitejs/plugin-react jsdom @testing-library/react @testing-library/user-event @testing-library/jest-dom @playwright/test`. Remove the demo page content.
- [ ] **Step 2: Write the failing tests.**
  - `format.test.ts`:
    - `inr(100000) === '₹1,00,000.00'`, `inr(-1240.5) === '-₹1,240.50'` and `inrWhole(10000000) === '₹1,00,00,000'`.
    - `istTime('2026-12-09T03:45:00Z') === '09:15'`, with the test run under `TZ=America/New_York` set in the vitest config's `env`, to prove the IST conversion.
  - `DisclaimerFooter.test.tsx`: the text `Practice money · education only · not advice` is in the document.
- [ ] **Step 3: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL: the modules are missing.
- [ ] **Step 4: Implement** the files above. `web/.env.example` lists the three `NEXT_PUBLIC_*` names with placeholder values only. `web/README.md` gets a first section on install, `npm run dev` on port 3000, and `npm run check`.
- [ ] **Step 5: Run them to see them pass.** Run `npm --prefix web run check`, then `npm --prefix web run build`. Expect both to PASS, and the build to succeed.
- [ ] **Step 6: Commit**
```bash
git add .gitignore web/package.json web/package-lock.json web/tsconfig.json web/next.config.ts web/eslint.config.mjs web/vitest.config.ts web/playwright.config.ts web/.env.example web/README.md web/src web/public web/next-env.d.ts
git commit -m "feat(web): Next.js scaffold, IST and rupee formatting, disclaimer footer, security headers"
```
(Add only the files create-next-app actually made. Check with `git status --short web` first.)

### Task 3: API client, backend discovery and the live socket

**Files:**
- Create: `web/src/lib/types.ts`, `web/src/lib/endpoint.ts`, `web/src/lib/api.ts`, `web/src/lib/live.ts`, `web/src/test/fakes.ts`
- Test: `web/src/lib/endpoint.test.ts`, `web/src/lib/api.test.ts`, `web/src/lib/live.test.ts`

**Interfaces:**
- Consumes: `supabase` and `env` (Task 2); the backend routes listed in `backend/api/*.py`; the WS protocol in `backend/api/ws.py`'s docstring.
- Produces:
  - `types.ts`: `Order`, `Fill`, `Wallet`, `Position`, `Holding`, `Trade`, `Me`, `MarketSnapshot`, `Candle`, `Preview`, `AdminUserSummary`, `Invite`, `FeedStatus`, `AuditRow`, `Outage`.
    - Their fields are the **database column names**.
    - `normalizeFill(e)` maps a WS fill event's `ltp → ltp_at_fill` and `at → filled_at`.
    - Numeric columns from Supabase may arrive as strings, so `toNum()` is applied in one place: `fromRow<T>()` and the normalizers.
  - `endpoint.ts`:
    - `getBackendUrl(): Promise<string>` returns `env.backendUrl` if set; otherwise `select url from backend_endpoint where id = 1`, cached.
    - `refreshBackendUrl(): Promise<string>` drops the cache and reads it again.
  - `api.ts`:
    - `class ApiError extends Error {status: number; detail: string}`.
    - `apiFetch<T>(path: string, init?: {method?: string; body?: unknown}): Promise<T>`, whose rules are:
      - Attach `Authorization: Bearer <session.access_token>` and send the body as JSON.
      - On a network failure (TypeError) or a 502/503/504 **with no JSON body**, call `refreshBackendUrl()` and retry once. If it still fails, throw `ApiError(0, 'Practice exchange offline. Lessons still work.')` and set `offline = true` in the exported `connection` signal.
      - On a 401, call `supabase.auth.refreshSession()` once and retry. If that fails, sign out and go to `/login`.
      - On a 403, throw an `ApiError` with the backend detail and call `onAccountBlocked(detail)`, which signs out and goes to `/login?reason=<detail>`. It never retries.
      - Anything else with JSON `detail` throws `ApiError(status, detail)`; a 422 with no detail uses the Global Constraints copy.
    - Typed wrappers:
      - `me()`, `acceptDisclaimer()`, `openWallet(amount)`, `resetWallet(amount)`.
      - `placeOrder(req)`, `previewOrder(req)`, `modifyOrder(id, patch)`, `cancelOrder(id)`.
      - `market()`, `candles(symbol)`, `savedDay(symbol, day)`, `health()`.
      - An `admin` namespace: `users()`, `user(id)`, `disable(id)`, `enable(id)`, `remove(id)`, `resetUserWallet(id, amount)`, `invites()`, `createInvite(name, email)`, `freshLink(id)`, `revokeInvite(id)`, `settings()`, `putSetting(key, value)`, `feed()`, `switchFeed(enabled)`, `audit(limit)`, `outages(limit)` and `corporateAction(body)`.
    - `connection` is a tiny observable `{offline: boolean, subscribe(fn)}`, and is reset to online after any successful call.
  - `live.ts`: `class LiveSocket` with these members:
    - `constructor(opts: {onEvent(e: LiveEvent): void; onState(s: 'connecting'|'ready'|'offline'): void; WebSocketImpl?: typeof WebSocket})`.
    - `start()`, `watch(symbols: string[])`, `stop()`.
  - How `LiveSocket` behaves:
    - It connects to `getBackendUrl()` with `https→wss` and `/ws` appended. On open it sends `{"type":"auth","token":<access token>}`. On `{"type":"ready"}` it sends the latest watch list.
    - `watch()` while ready sends `{"type":"watch","symbols":[…first 50…]}` at once.
    - On close it acts by code:
      - **4401:** refresh the session, then reconnect at once (no backoff). If the refresh fails, `onAccountBlocked` is not called; it signs out and goes to `/login`.
      - **4403:** call `onAccountBlocked(reason)` and do not reconnect.
      - **4400 and 1008:** log and do not reconnect.
      - **Anything else**, network loss included: call `refreshBackendUrl()` and reconnect with backoff 1 s, 2 s, 5 s, 10 s, then every 10 s. State is `offline` after the second failed try.
    - `LiveEvent` is the union of `price`, `feed`, `watching`, `order`, `fill`, `wallet`, `position`, `holding` and `trade`, with fields as in `backend/events.py`.
  - `fakes.ts`: `FakeSocket`, which records sends and lets a test emit open, message and close; and `fakeSupabase(session)`.

- [ ] **Step 1: Write the failing tests.**
  - `endpoint.test.ts`: the env override wins. Without it, the row is read once and cached. `refreshBackendUrl` reads it again.
  - `api.test.ts`, with a fetch mock:
    - `sends bearer token`.
    - `network error re-reads endpoint and retries once`: the first URL fails, the second URL succeeds, and the call resolves (Review Focus 1).
    - `offline after retry fails`: throws `ApiError(0)` with the exact offline copy, and `connection.offline === true`.
    - `401 refreshes session once then retries` (Review Focus 2).
    - `401 twice signs out`.
    - `403 calls onAccountBlocked with detail and does not retry`: the fetch is called once (Review Focus 5).
    - `refusal detail is passed through`: a 409 `{"detail":"Not enough free cash"}` gives `ApiError.detail === 'Not enough free cash'`.
    - `422 without detail uses the default copy`.
  - `live.test.ts`, with `FakeSocket`:
    - `sends auth first then watch after ready`.
    - `watch caps at 50`.
    - `4401 refreshes and reconnects without backoff` (Review Focus 2).
    - `4403 calls onAccountBlocked and stays closed` (Review Focus 5).
    - `abnormal close re-reads endpoint and backs off 1s,2s`, using fake timers (Review Focus 1).
    - `fill event is normalized`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/lib/types.ts web/src/lib/endpoint.ts web/src/lib/api.ts web/src/lib/live.ts web/src/test/fakes.ts web/src/lib/*.test.ts
git commit -m "feat(web): backend discovery, API client with token refresh and offline handling, live socket"
```

### Task 4: Sign-in, invite welcome, disclaimer, choose amount, profile

**Files:**
- Create: `web/src/lib/session.tsx`, `web/src/app/login/page.tsx`, `web/src/app/welcome/page.tsx`, `web/src/app/disclaimer/page.tsx`, `web/src/app/start/page.tsx`, `web/src/app/profile/page.tsx`, `web/src/components/AmountPicker.tsx`, `web/src/components/AppShell.tsx` (nav: Home · Play · Trades · Wallet · Profile, plus Admin for `super_admin`, plus a Help menu slot used by Task 10)
- Modify: `web/src/app/layout.tsx` (wrap in `SessionProvider`)
- Test: `web/src/lib/session.test.tsx`, `web/src/app/welcome/welcome.test.tsx`, `web/src/components/AmountPicker.test.tsx`, `web/src/app/login/login.test.tsx`

**Interfaces:**
- Consumes: `supabase`, `api.me/acceptDisclaimer/openWallet`, `onAccountBlocked` (Task 3).
- Produces:
  - `SessionProvider`, and `useSession(): {session, loading}`.
  - `useMe(): {me: Me | null, reload(): Promise<void>}`.
  - `nextStep(me: Me | null, hasSession: boolean): '/login' | '/disclaimer' | '/start' | null`, a pure function:
    - No session → `/login`.
    - `profile.disclaimer_accepted_at == null` → `/disclaimer`.
    - `wallet == null` → `/start`.
    - Otherwise `null`.
  - `<RequireStep>` wraps every signed-in page and redirects to `nextStep`. Admin pages also require `role === 'super_admin'`; anyone else is redirected to `/`.
- Page behaviour:
  - **`/login`:**
    - Email and password through `signInWithPassword`. A wrong password shows Supabase's message.
    - `?reason=` is shown in an alert box when present (Review Focus 5).
    - There is no sign-up link. Below the form: `Forgot your password? Ask the admin for a new invite link.`
  - **`/welcome`:**
    - After supabase-js handles the hash, a session with an invite shows a "Set your password" form: a password of at least 8 characters, typed twice, saved with `supabase.auth.updateUser({password})`. On success it goes on to `nextStep`.
    - A hash with `error`/`error_code`, or no session after the hash was handled, shows exactly `This invite link has expired or was already used. Ask the admin for a new one.` with a link to `/login` (Review Focus 4).
  - **`/disclaimer`:**
    - Text: this is practice with virtual money, for education only, not investment advice; prices may be delayed; nothing here is a tip to buy or sell.
    - A checkbox, `I understand this is practice only`, and a Continue button calling `acceptDisclaimer()`.
  - **`/start`:**
    - `<AmountPicker limits={me.wallet_limits} onPick(amount)>` shows one button per preset (`inrWhole`) and a Custom field that only accepts a number between `min` and `max`, with the inline message `Choose between ₹10,000 and ₹1,00,00,000`, built from the limits.
    - It shows the hint copy and calls `openWallet`; a backend refusal's detail is shown inline.
  - **`/profile`:** the name and email, a Change password form (`updateUser`), and Sign out.

- [ ] **Step 1: Write the failing tests.**
  - `session.test.tsx`: the `nextStep` truth table above, all four cases.
  - `welcome.test.tsx`:
    - With location hash `#error=access_denied&error_code=otp_expired` and no session, the expired copy shows and no password field exists (Review Focus 4).
    - With a session, two different passwords show `Passwords do not match` and do not call `updateUser`.
    - A 7-character password shows `Use at least 8 characters`.
  - `AmountPicker.test.tsx`:
    - Renders presets from props, not hard-coded: given `[20000]`, it shows `₹20,000`.
    - A custom 5000 with min 10000 shows the range message and does not call `onPick`.
    - A custom 250000 calls `onPick(250000)`.
  - `login.test.tsx`: `?reason=Account disabled` shows `Account disabled`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/lib/session.tsx web/src/lib/session.test.tsx web/src/app/login web/src/app/welcome web/src/app/disclaimer web/src/app/start web/src/app/profile web/src/components/AmountPicker.tsx web/src/components/AmountPicker.test.tsx web/src/components/AppShell.tsx web/src/app/layout.tsx
git commit -m "feat(web): sign-in, invite welcome with password, disclaimer, choose practice amount, profile"
```

### Task 5: Playground store: rows, live events, prices and P&L

**Files:**
- Create: `web/src/lib/book.ts`, `web/src/lib/store.tsx`, `web/src/lib/watch.ts`
- Test: `web/src/lib/book.test.ts`, `web/src/lib/watch.test.ts`, `web/src/lib/store.test.tsx`

**Interfaces:**
- Consumes: `types.ts`, `normalizeFill`, `LiveSocket`, `api.market()` (Task 3); `supabase` (Task 2); `useMe` (Task 4).
- Produces:
  - `book.ts`, all pure:
    - `upsertOrder(list: Order[], o: Order): Order[]` keeps the newest `updated_at` per id and sorts by `placed_at` descending.
    - `applyBookEvent(list: Position[], e: {wallet_id, symbol, qty, avg_price}): Position[]` removes the row when `qty === 0`. The same function is used for holdings.
    - `unrealised(p: {qty, avg_price}, ltp: number | null): number | null` is `(ltp - avg_price) * qty`, rounded to 2, or null without an LTP.
    - `todayPnl(trades: Trade[], positions: Position[], prices: Record<string, number>, now: Date): number` is the sum of `net` of trades with `closed_at` on today's IST date, plus the unrealised P&L of open MIS positions. **Ruling:** this is the "Today" figure in the header; holdings' unrealised P&L is shown in the Holdings tab, not in Today.
    - `totalCharges(trades: Trade[]): number`.
  - `watch.ts`:
    - `loadWatchlist(universe: string[]): string[]` reads localStorage `tp.watchlist`, drops symbols no longer in the universe, and defaults to the first 10 of the universe.
    - `saveWatchlist(list)` stores at most 50.
    - `watchSet({selected, positions, holdings, openOrders, watchlist}): string[]` returns them in that priority order, deduplicated, capped at 50 (the backend `MAX_WATCH`).
  - `store.tsx`: `<PlaygroundProvider>` and `usePlayground()`, which return `{wallet, orders, positions, holdings, trades, prices: Record<string, {ltp, at, stale}>, market: {open, next_open, delayed}, liveState, selected, select(symbol), watchlist, setWatchlist}`.
    - On mount it loads the active wallet's rows from Supabase: `wallets` where `active`; `orders`, `positions`, `holdings` and `trades` for that `wallet_id`; orders and trades newest first, limit 200. It then loads `api.market()` for the snapshot and starts `LiveSocket`.
    - Events merge through the `book.ts` functions. A `wallet` event replaces cash, `blocked_cash` and `free_cash`. A `feed` event sets `market.delayed`. A `price` event updates `prices`.
    - Events whose `wallet_id` is not the active wallet's are ignored (an admin reset gives a new wallet; on a `wallet` event with an unknown id, reload everything).
    - The watch set is re-sent whenever its inputs change. `api.market()` is polled every 30 s to refresh the open flag, `next_open` and the LTPs of unwatched symbols.

- [ ] **Step 1: Write the failing tests.**
  - `book.test.ts`:
    - `upsertOrder` replaces an order with a newer `updated_at` and ignores an older one.
    - `applyBookEvent` with qty 0 removes the row.
    - `unrealised({qty:10, avg_price:100}, 103.5) === 35`, and null without an LTP.
    - `todayPnl` counts a trade closed at `2026-12-09T09:00:00Z` (14:30 IST, today) and not one closed at `2026-12-08T18:00:00Z` (23:30 IST on the 8th) when now is `2026-12-09T05:00:00Z`, and adds MIS unrealised but not CNC.
  - `watch.test.ts`:
    - The priority order holds, and the result is capped at 50 with `selected` always kept.
    - A stored symbol missing from the universe is dropped.
  - `store.test.tsx`, with a fake supabase, `FakeSocket` and a fetch mock:
    - An `order` event then a `fill` event update the orders list.
    - A `wallet` event changes `free_cash`.
    - An event for another `wallet_id` is ignored.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/lib/book.ts web/src/lib/book.test.ts web/src/lib/watch.ts web/src/lib/watch.test.ts web/src/lib/store.tsx web/src/lib/store.test.tsx
git commit -m "feat(web): playground store merging Supabase rows with live events, P&L helpers, watch set"
```

### Task 6: Playground: watchlist, stock panel, chart and order form

**Files:**
- Create: `web/src/app/play/page.tsx`, `web/src/components/Watchlist.tsx`, `web/src/components/StockPanel.tsx`, `web/src/components/PriceChart.tsx`, `web/src/components/OrderForm.tsx`, `web/src/components/MarketBanner.tsx`, `web/src/lib/orderForm.ts`
- Test: `web/src/lib/orderForm.test.ts`, `web/src/components/OrderForm.test.tsx`, `web/src/components/MarketBanner.test.tsx`

**Interfaces:**
- Consumes: `usePlayground` (Task 5); `api.placeOrder/previewOrder/candles` (Tasks 1, 3); `inr`, `istDateTime` (Task 2).
- Produces:
  - `orderForm.ts`, all pure:
    - `type FormState = {side: 'BUY'|'SELL'; product: 'MIS'|'CNC'; type: 'MARKET'|'LIMIT'|'SL'|'SL-M'; qty: string; limit: string; trigger: string}`.
    - `validate(f: FormState): string | null` gives the first message in this order:
      1. `Quantity must be a whole number of at least 1`.
      2. `Enter a limit price` (LIMIT and SL).
      3. `Enter a trigger price` (SL and SL-M).
      4. `Price must be a multiple of ₹0.05`. Check with integer paise: `Math.round(p*100) % 5 === 0`.
      5. `Price must be greater than 0`.
    - `toRequest(f, symbol, clientOrderId): OrderRequest` sends only the prices this type uses, as numbers.
    - `newClientOrderId(): string` is `crypto.randomUUID()` with the dashes kept, which matches `^[A-Za-z0-9_-]+$`.
  - `<MarketBanner market liveState/>`, which picks one message, in this priority:
    1. Offline (`liveState === 'offline'` or `connection.offline`): the offline copy.
    2. `Market closed · opens <istDateTime(next_open)>`, with a link `Read a lesson meanwhile` to `/`.
    3. `Prices delayed` when `market.delayed`.
    4. Nothing.
  - `<Watchlist>`:
    - Rows show the symbol, the LTP (`inr`) and a ▲/▼ arrow against the previous LTP seen.
    - A stale price is greyed, with the tooltip `Price not live right now`.
    - Tap selects the symbol. An Edit mode adds or removes symbols with a search over the universe.
    - **Ruling:** no % change column in Phase 1 (the backend has no previous close).
  - `<PriceChart symbol>` loads `api.candles(symbol)` and draws 1-minute candles with lightweight-charts. It updates the last candle from live prices, building the current minute's OHLC, and shows the TradingView attribution link.
  - `<OrderForm symbol>`:
    - BUY/SELL toggle, Qty, Type select, Limit and/or Trigger fields as the type needs, Product (Intraday = MIS, Delivery = CNC).
    - A line `Est. charges ₹x · Needs ₹y` from `previewOrder`, debounced 300 ms after the last valid change. A preview with `ok:false` shows its `reason` under the line.
    - The button reads `Place practice order`.
    - **Submit rules (Review Focus 3):**
      - Create one `clientOrderId` when the form becomes valid for submit, and keep it until the response arrives.
      - The button is disabled while in flight.
      - A network-level retry inside `apiFetch` reuses the same body.
      - On a 201 or 200, show `Order placed` or, for a REJECTED status, `Rejected: <reject_reason>`, then make a fresh id.
      - On an `ApiError`, show its detail and keep the id, so a retry is the same order.

- [ ] **Step 1: Write the failing tests.**
  - `orderForm.test.ts`:
    - qty `'1.5'` and `'0'` both fail with the quantity message.
    - LIMIT with limit `'100.03'` fails with the tick message; `'100.05'` passes.
    - `toRequest` for MARKET has no `limit_price` or `trigger_price`; for SL it has both.
    - `newClientOrderId()` matches the backend pattern.
  - `OrderForm.test.tsx`, with mocked api and fake timers:
    - `preview shows charges and needs`: `previewOrder` gives `{ok:true, charges:18.4, needs:39068}` and the text `Est. charges ₹18.40 · Needs ₹39,068.00` appears.
    - `double click places once`: two rapid clicks give one `placeOrder` call (Review Focus 3).
    - `retry after error reuses client_order_id`: the first call rejects with `ApiError(0)` and the second click sends the same `client_order_id` (Review Focus 3).
    - `refusal detail shown`: `ApiError(409,'Market closed')` shows `Market closed`.
  - `MarketBanner.test.tsx`:
    - The offline copy wins over closed.
    - Closed shows the next open in IST: `2026-12-10T03:45:00Z` shows `10 Dec, 09:15 IST`.
    - Delayed shows `Prices delayed`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement.** Lay out the play page as the phone mockup in spec §12: header, tabs, list, then the stock panel. On wide screens the list and the panel sit side by side.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/app/play web/src/components/Watchlist.tsx web/src/components/StockPanel.tsx web/src/components/PriceChart.tsx web/src/components/OrderForm.tsx web/src/components/OrderForm.test.tsx web/src/components/MarketBanner.tsx web/src/components/MarketBanner.test.tsx web/src/lib/orderForm.ts web/src/lib/orderForm.test.ts
git commit -m "feat(web): playground watchlist, live chart, order form with preview and idempotent submit, market banner"
```

### Task 7: Playground: wallet header, Orders, Positions and Holdings tabs

**Files:**
- Create: `web/src/components/WalletHeader.tsx`, `web/src/components/OrdersTab.tsx`, `web/src/components/ModifyOrderDialog.tsx`, `web/src/components/PositionsTab.tsx`, `web/src/components/HoldingsTab.tsx`
- Modify: `web/src/app/play/page.tsx` (the tabs `Watchlist · Positions · Orders · Holdings`)
- Test: `web/src/components/OrdersTab.test.tsx`, `web/src/components/PositionsTab.test.tsx`, `web/src/components/WalletHeader.test.tsx`

**Interfaces:**
- Consumes: `usePlayground`, `unrealised`, `todayPnl` (Task 5); `api.modifyOrder/cancelOrder` (Task 3); `OrderForm` for the exit action (Task 6).
- Produces:
  - `<WalletHeader>` shows `Wallet <inr(start_amount)>  Free <inr(free_cash)>  Today <signed inr(todayPnl)>`, green for a profit and red for a loss, each with its sign.
  - `<OrdersTab>`:
    - Open orders first, then today's other orders. Each row shows the symbol, side, product, type, qty, prices, status and time (`istTime`).
    - `reject_reason` is shown for REJECTED orders.
    - A fill with source `catch_up` shows the backend note under its order.
    - OPEN LIMIT, SL and SL-M orders have **Modify**, which opens `<ModifyOrderDialog>` with qty and the prices the type uses, validated with `validate`, then calls `modifyOrder`. They also have **Cancel**, behind a confirm (`Cancel this order?`), which calls `cancelOrder`.
    - MARKET orders have neither. Square-off orders (`square_off`) show the label `Auto square-off 15:10`.
  - `<PositionsTab>`:
    - MIS positions show qty, average, LTP, unrealised P&L, and an **Exit** button that pre-fills the order form with SELL, MIS, MARKET and the full qty.
    - Under the list: `Intraday positions are squared off automatically at 15:10 IST.`, with the time taken from settings (`settings` table row `mis_times.squareoff`).
  - `<HoldingsTab>`:
    - CNC holdings with the same columns, and **Sell**, which pre-fills SELL, CNC, LIMIT.
    - Under the list, exactly: `Dividends are not added in practice.` (spec §6).

- [ ] **Step 1: Write the failing tests.**
  - `OrdersTab.test.tsx`:
    - An OPEN LIMIT row has Modify and Cancel; a FILLED row has neither.
    - Confirming cancel calls `cancelOrder(id)`.
    - A modify with price `'10.02'` shows the tick message and does not call the api.
    - A REJECTED row shows its reason.
    - A catch-up fill shows the note text it was given.
  - `PositionsTab.test.tsx`: unrealised is shown via `inr`, and Exit pre-fills SELL MIS MARKET with the position qty.
  - `WalletHeader.test.tsx`: a negative Today shows `-₹1,240.50` with the loss style.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/components/WalletHeader.tsx web/src/components/WalletHeader.test.tsx web/src/components/OrdersTab.tsx web/src/components/OrdersTab.test.tsx web/src/components/ModifyOrderDialog.tsx web/src/components/PositionsTab.tsx web/src/components/PositionsTab.test.tsx web/src/components/HoldingsTab.tsx web/src/app/play/page.tsx
git commit -m "feat(web): wallet header, orders with modify and cancel, positions with exit, holdings"
```

### Task 8: Trade history and trade detail

**Files:**
- Create: `web/src/app/trades/page.tsx`, `web/src/app/trades/[id]/page.tsx`, `web/src/components/DayChart.tsx`, `web/src/components/ChargesTable.tsx`, `web/src/lib/whyFilled.ts`
- Test: `web/src/lib/whyFilled.test.ts`, `web/src/components/ChargesTable.test.tsx`

**Interfaces:**
- Consumes:
  - `supabase` reads of `trades`, `fills` and `orders` (own rows, under RLS).
  - `api.savedDay(symbol, day)` (Tasks 1, 3); `inr`, `istDateTime`.
- Produces:
  - **`/trades`:** the closed trades of the active wallet, newest first. Each row shows the symbol, product, qty, buy, sell and net (signed, coloured), and links to `/trades/<id>`. The total net and total charges sit at the top.
  - **`/trades/[id]`:**
    - It loads the trade, its sell fill (`sell_fill_id`), its buy fill (`buy_fill_id`, when it is a uuid) and both orders.
    - `<DayChart symbol day markers>` draws `savedDay(symbol, IST date of closed_at)` with an entry marker at the buy fill's time and price and an exit marker at the sell fill's. A 404 shows `The day chart is saved after 15:45 IST on trading days.` The chart shows the attribution link.
    - `<ChargesTable charges>` lists each key of the buy and sell fills' `charges` json (brokerage, STT, exchange, SEBI, stamp, GST, total) for both legs, with the label `Estimated charges`.
    - Below that, the "Why it filled here" text for each leg.
  - `whyFilled(order: Order, fill: Fill): string`, a pure function with these exact templates (`inr` for amounts):
    - **MARKET BUY:** `Market buy: filled at the next live price ₹{ltp} plus 0.05% slippage, rounded to the ₹0.05 tick → ₹{price}.`
    - **MARKET SELL:** the same with `minus` (and `Market sell`).
    - **LIMIT BUY:** `Limit buy at ₹{limit}: filled when the price reached ₹{ltp}, at the better of your limit and that price → ₹{price}.`
    - **LIMIT SELL:** the same wording with `Limit sell`.
    - **SL-M:** `Stop-market: the price crossed your trigger ₹{trigger}, so it filled like a market order at ₹{price}.`
    - **SL:** `Stop-limit: the price crossed your trigger ₹{trigger}, then it filled as a limit order at ₹{price}.`
    - **Square-off order:** `Intraday auto square-off at 15:10 at the live price minus slippage → ₹{price}.`
    - **Catch-up fill:** prefix `Filled while the practice exchange was offline, using minute prices. `

- [ ] **Step 1: Write the failing tests.**
  - `whyFilled.test.ts`: one case per template with exact expected strings, using `ltp_at_fill: 100`, `price: 100.05` for a market buy, and a catch-up LIMIT that has the prefix.
  - `ChargesTable.test.tsx`: renders each charge key and the `Estimated charges` label, and the total equals `buy.total + sell.total` shown via `inr`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/app/trades web/src/components/DayChart.tsx web/src/components/ChargesTable.tsx web/src/components/ChargesTable.test.tsx web/src/lib/whyFilled.ts web/src/lib/whyFilled.test.ts
git commit -m "feat(web): trade history and trade detail with day chart, charges and why-it-filled"
```

### Task 9: Home and Wallet & reset

**Files:**
- Create: `web/src/app/page.tsx` (replaces the scaffold page), `web/src/app/wallet/page.tsx`
- Test: `web/src/app/wallet/wallet.test.tsx`

**Interfaces:**
- Consumes: `useMe`, `RequireStep` (Task 4); `AmountPicker` (Task 4); `api.resetWallet`; `usePlayground` is not needed (the page reads wallet rows directly).
- Produces:
  - **Home:**
    - A greeting with the name, the wallet summary (start, free), and an `Open the playground` button.
    - A `Lessons` card reading `Lessons are on the way.`, which Plan 5 replaces with the path map.
    - When the market is closed, `Market closed · opens …` from `api.market()`.
  - **`/wallet`:**
    - The current wallet's start, cash, blocked and free amounts and the reset count (`me.reset_count`).
    - A **Reset practice wallet** section with `<AmountPicker>` and a confirm, exactly: `Start again with {inrWhole(amount)}? Your old orders and trades are kept in your history.`
    - A refusal detail from the backend (open orders or positions) is shown inline as given.
    - After success, reload `me` and the playground state.

- [ ] **Step 1: Write the failing test** `wallet.test.tsx`:
  - The confirm text shows the chosen amount.
  - A rejected reset with `ApiError(409, 'Close your open orders and positions first')` shows that text.
  - A successful reset calls `resetWallet(500000)` then `me.reload`.
- [ ] **Step 2: Run it to see it fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the two pages.
- [ ] **Step 4: Run it to see it pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/app/page.tsx web/src/app/wallet
git commit -m "feat(web): home and wallet reset"
```

### Task 10: Guided tour

**Files:**
- Create: `web/src/lib/tour.ts`, `web/src/components/HelpMenu.tsx`
- Modify: `web/src/app/play/page.tsx` and the playground components (add `data-tour` attributes), `web/src/components/AppShell.tsx` (mount `HelpMenu`)
- Test: `web/src/lib/tour.test.ts`

**Interfaces:**
- Consumes: driver.js; the playground DOM.
- Produces:
  - `TOUR_STEPS: {element: string; title: string; text: string}[]`, in this order with these `data-tour` targets: `watchlist`, `stock`, `order-form`, `order-type`, `positions-tab`, `wallet-header` (P&L). Write the copy in plain words, one or two sentences per step, with no advice.
  - `maybeStartTour(): boolean` starts the tour only if localStorage `tp.tour.done` is not set, and sets it when the tour ends or is closed.
  - `startTour()` always starts it.
  - `<HelpMenu>` has an item `Replay the playground tour` that goes to `/play?tour=1`, and the play page calls `startTour()` when it sees `tour=1`.

- [ ] **Step 1: Write the failing test** `tour.test.ts`:
  - The steps are in the order above, and every `element` is `[data-tour="…"]`.
  - `maybeStartTour` returns true the first time and false after done is set (driver.js mocked).
- [ ] **Step 2: Run it to see it fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement.** Import the driver.js CSS in the play page only.
- [ ] **Step 4: Run it to see it pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/lib/tour.ts web/src/lib/tour.test.ts web/src/components/HelpMenu.tsx web/src/components/AppShell.tsx web/src/app/play/page.tsx web/src/components/Watchlist.tsx web/src/components/StockPanel.tsx web/src/components/OrderForm.tsx web/src/components/WalletHeader.tsx
git commit -m "feat(web): guided playground tour on first visit, replay from help menu"
```

### Task 11: Admin: users and invites

**Files:**
- Create: `web/src/app/admin/layout.tsx` (admin guard plus sub-nav: Users · Invites · Settings · Feed · Audit · Outages · Corporate actions), `web/src/app/admin/page.tsx` (redirects to users), `web/src/app/admin/users/page.tsx`, `web/src/app/admin/users/[id]/page.tsx`, `web/src/app/admin/invites/page.tsx`, `web/src/components/CopyLink.tsx`
- Test: `web/src/app/admin/invites/invites.test.tsx`, `web/src/app/admin/users/users.test.tsx`

**Interfaces:**
- Consumes: `api.admin.*` (Task 3); `RequireStep` with the admin rule (Task 4); `AmountPicker` (Task 4).
- Produces:
  - **Users:**
    - A table with name, email, role, disabled, the active wallet (start/free), reset count and open orders.
    - Row actions: Disable or Enable, Delete, behind a confirm whose text must be typed: `Type DELETE to remove <name> and all their practice data.` Delete calls `admin.remove`.
    - The caller's own row has no actions (the backend refuses with `You cannot change your own account here`).
  - **User detail:**
    - Read-only profile, wallets, the latest 50 orders, positions, holdings and lesson progress.
    - Reset wallet for them with `AmountPicker` and a confirm.
  - **Invites:**
    - A form with name and email, then **Create invite**, which calls `admin.createInvite`. It shows the returned `link` once in `<CopyLink>` (a read-only field plus a Copy button using `navigator.clipboard.writeText`), with the warning `Send this link yourself. It works once and expires in 24 hours.`
    - The pending list shows email, name, `expires_at` (`istDateTime`), an `Expired` badge when `expired`, **New link** (`admin.freshLink`, shown with `CopyLink`), and **Revoke** behind a confirm.
    - A 409 detail, e.g. `An invite for this email is already pending`, is shown inline.
    - Links are never put in the URL, localStorage or the console.

- [ ] **Step 1: Write the failing tests.**
  - `invites.test.tsx`:
    - Create shows the link in `CopyLink` and Copy calls `clipboard.writeText` with it.
    - A 409 shows its detail.
    - An expired invite shows the `Expired` badge.
    - Revoke asks for confirmation first.
  - `users.test.tsx`:
    - Delete stays disabled until `DELETE` is typed.
    - The own row has no action buttons.
    - Disable calls `admin.disable(id)`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/app/admin web/src/components/CopyLink.tsx
git commit -m "feat(web): admin users (disable, delete, reset wallet, detail) and invites (create, copy link, new link, revoke)"
```

### Task 12: Admin: settings, feed health, audit, outages, corporate actions

**Files:**
- Create: `web/src/app/admin/settings/page.tsx`, `web/src/app/admin/feed/page.tsx`, `web/src/app/admin/audit/page.tsx`, `web/src/app/admin/outages/page.tsx`, `web/src/app/admin/corporate-actions/page.tsx`
- Test: `web/src/app/admin/settings/settings.test.tsx`, `web/src/app/admin/feed/feed.test.tsx`

**Interfaces:**
- Consumes: `api.admin.settings/putSetting/feed/switchFeed/audit/outages/corporateAction`, and `api.health()` for `calendar_warning`.
- Produces:
  - **Settings:** one card per key from `GET /admin/settings`. Each saves through `putSetting(key, value)` and shows the 422 or 409 detail inline:
    - `universe`: a textarea with one symbol per line.
    - `wallet_limits`: min, max and presets as a comma list.
    - `charges`: intraday and delivery rate fields, labelled `Estimated rates`.
    - `mis_times`: entry_cutoff and squareoff as `HH:MM`.
    - `invite_days`: a number.
    - `feed_enabled` is only on the Feed page.
  - **Feed:**
    - The fields of `GET /admin/feed`: enabled, provider, `last_tick_at` (`istDateTime`), ticks and requests in the last minute against `request_limit_per_minute`, stale symbols, delayed, `login.logged_in` (red `Price feed not logged in` when false), and `live.connected`.
    - Refreshes every 10 s.
    - A **kill switch** button, `Turn feed off` / `Turn feed on`, behind a confirm, calling `switchFeed`.
    - Shows `calendar_warning` from `/health` when present.
  - **Audit:** the latest 100 rows: time, actor, action, target, details as compact JSON.
  - **Outages:** started, ended, symbols, caught up, problems. Rows with `problems` and no `caught_up_at` are highlighted as `Needs attention`.
  - **Corporate actions:** a form with symbol, kind (split/bonus), ratio num : den and ex-date, calling `corporateAction`, behind a confirm that names the effect, e.g. `Apply a 1:2 split to TCS for every user?`. The refusal detail is shown as given.

- [ ] **Step 1: Write the failing tests.**
  - `settings.test.tsx`:
    - Saving the universe textarea `tcs\nINFY` sends `['tcs','INFY']`, since the backend cleans it.
    - A 422 detail `Universe has duplicate symbols` is shown.
  - `feed.test.tsx`:
    - `login.logged_in:false` shows `Price feed not logged in`.
    - The kill switch asks to confirm, then calls `switchFeed(false)`.
- [ ] **Step 2: Run them to see them fail.** Run `npm --prefix web test`. Expect it to FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run them to see them pass.** Run `npm --prefix web run check`. Expect it to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/src/app/admin/settings web/src/app/admin/feed web/src/app/admin/audit web/src/app/admin/outages web/src/app/admin/corporate-actions
git commit -m "feat(web): admin settings, feed health with kill switch, audit log, outages, corporate actions"
```

### Task 13: End-to-end journey and deploy runbook

**Files:**
- Create: `web/e2e/fixtures.ts`, `web/e2e/journey.spec.ts`, `web/e2e/admin.spec.ts`, `web/e2e/resilience.spec.ts`
- Modify: `web/playwright.config.ts`, `web/README.md` (deploy runbook), `backend/README.md` (point sections 2 and 4 at the web app)

**Interfaces:**
- Consumes: the whole app.
- Produces:
  - `fixtures.ts` holds a mocked world, with no real Supabase and no backend:
    - `page.route` answers Supabase Auth (`/auth/v1/token`, `/auth/v1/user`) and REST (`/rest/v1/backend_endpoint`, `wallets`, `orders`, `positions`, `holdings`, `trades`, `settings`) from an in-memory model.
    - It answers the backend at `http://backend.test` (`/me`, `/me/disclaimer`, `/wallet`, `/orders`, `/orders/preview`, `/market`, `/market/*/candles`).
    - `page.routeWebSocket('ws://backend.test/ws', …)` plays the WS protocol: auth → ready, watch → watching plus a price, an order placed → an `order` event, a cancel → an `order` event with CANCELLED.
    - It is a fake feed with a fixed LTP of 3912.40 for TCS.
  - The Playwright config runs `next dev` on port 3000 with `NEXT_PUBLIC_BACKEND_URL=http://backend.test`, `NEXT_PUBLIC_SUPABASE_URL=http://supabase.test` and a dummy publishable key.

- [ ] **Step 1: Write the specs.**
  - **`journey.spec.ts`** (spec §15 without the lesson step, which Plan 5 adds), as one test:
    1. Open `/welcome#access_token=…&refresh_token=…&type=invite` with tokens the mock accepts.
    2. Set the password.
    3. Accept the disclaimer.
    4. Choose `₹1,00,000`.
    5. On `/play`, the tour appears; close it.
    6. Select TCS, choose Limit, price `3905.00`, qty 10, and see `Est. charges`.
    7. Place it; the order shows OPEN in the Orders tab.
    8. Cancel it; the order shows CANCELLED.
    9. Assert the disclaimer footer is visible on every page visited.
  - **`journey.spec.ts`, second test:** `expired invite link shows the expired message` (Review Focus 4).
  - **`admin.spec.ts`:** a super_admin creates an invite and sees a copyable link; a learner opening `/admin` lands on `/`.
  - **`resilience.spec.ts`:**
    - `backend address change`: the first backend host refuses connections, `backend_endpoint` then returns a second host, and the playground loads with no offline banner (Review Focus 1).
    - `offline banner`: both hosts are down, and the exact offline copy shows.
    - `disabled while signed in`: the WS closes with 4403 `Account disabled`, and the page lands on `/login` showing `Account disabled` (Review Focus 5).
- [ ] **Step 2: Run them.** Run `npx --prefix web playwright install chromium` (once), then `npm --prefix web run e2e`. Expect it to PASS. Fix the app, not the specs, when a step fails for a real reason.
- [ ] **Step 3: Write the deploy runbook** in `web/README.md`, with the owner's steps:
  1. Create a Vercel project with root `web/`.
  2. Set `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` in Vercel's settings yourself; never `NEXT_PUBLIC_BACKEND_URL` in production.
  3. In Supabase Auth URL configuration, set the Site URL and Redirect URLs to the Vercel address and `<address>/welcome`.
  4. Set the backend `WEB_ORIGIN` in `~/TraderApp/.env` to the Vercel address and restart the service.
  5. Run `bootstrap_admin` and open the link on your phone.
  6. A first-day checklist: sign in, place and cancel a Limit order, see the admin feed page.

  In `backend/README.md` sections 2 and 4, replace the "arrives with the web app (Plan 4)" note with a pointer to `web/README.md`.
- [ ] **Step 4: Run every check.** Run `npm --prefix web run check && npm --prefix web run build && npm --prefix web run e2e && uv run pytest -q -W error`. Expect all of them to PASS.
- [ ] **Step 5: Commit**
```bash
git add web/e2e web/playwright.config.ts web/README.md backend/README.md
git commit -m "test(web): end-to-end invite-to-order journey, admin and resilience; Vercel deploy runbook"
```

---

## Rulings in this plan (Claude's calls; the owner can override)

- **Trade detail day chart.** It is read through a new backend route (`GET /days/...`), not a Storage policy, so the bucket stays private and readable only by the backend's key.
- **Order form estimate.** It comes from a new backend route (`POST /orders/preview`) rather than a TypeScript copy of the charge rules, so the browser always shows exactly what the exchange will block.
- **No % change column on the watchlist.** The backend has no previous close. The cost if wrong is a small backend addition (a `prev_close` per symbol, from one quote batch at 09:15) plus one column.
- **Watchlist storage.** It lives in localStorage, with no new table. Live prices stream for at most 50 symbols at a time, the backend cap; others refresh every 30 s from `GET /market`.
- **"Today" P&L** is trades closed today plus open intraday positions; holdings' P&L shows in its own tab.
- **No self-service "forgot password"** in Phase 1, because Supabase would need email sending. A learner asks the admin for a new invite link.
- **End-to-end tests run against a mocked Supabase and a mocked backend,** so they need no secrets and never touch a real project. The first-day checklist in `web/README.md` covers the real wiring.
