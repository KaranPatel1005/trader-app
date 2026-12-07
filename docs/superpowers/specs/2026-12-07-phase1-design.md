# Trader-App — Phase 1 Design

_Status: **approved by owner 2026-12-07** (builder check done; owner answered: catch-up, automatic login, free tunnel)_
_Background: `~/Desktop/trade/IDEA_REVIEW.md`, `PRICE_DATA_OPTIONS.md`, `BROKER_API_COMPARISON.md`,
`paper-trading/PAPER_TRADING_ANALYSIS.md`._

Markers: **[owner]** = decided by the owner. **[Claude]** = Claude's call, the owner can override.

---

## 1. Intent

The owner is new to trading. Online material is scattered and mostly walls of text, and people learn differently:
some by reading, some by guided steps, some only by doing. Trader-App is a place to **learn trading with joy and
no fear of losing real money**. It has lessons, guided tours and quizzes, and a practice playground that behaves
like a real broker app but uses virtual money. **[owner]**

**Audience:** a small invited group (tens of people) **[owner]**. It is built so that it can become a product
later **[owner]**.

**Success for Phase 1:** an invited friend can open a link on their phone, set a password, pick a practice
amount, take the first lessons, and place practice buy and sell orders against **live NSE prices**. They see
fills, charges and profit or loss behave the way a real broker would, and the owner can manage everyone from an
admin screen.

## 2. Goals, non-goals, anti-goals

**Goals (Phase 1)**
1. Invite-only accounts with roles: super admin and learner. **[owner]**
2. Each learner has a practice wallet with a token amount **they choose**, plus reset. **[owner]**
3. A manual practice playground for NSE **equities** on **live Groww prices**. **[owner]**
4. Lessons, guided tours and quizzes. Claude writes the lessons with sources and the owner reviews them. **[owner]**
5. An admin screen for users, invites, wallets and the price feed.
6. Save each stock-day that was actually traded, compressed and shared between users, for later review. **[owner]**

**Non-goals (later phases)**
- Auto paper-trading robots per user, rule editor, pause/stop/resume: Phase 2 **[owner]**
- Options, option chain, margin: Phase 3 **[owner]**
- Arena, games, leaderboards, cohorts: Phase 4
- **Replay of past days and the made-up market: not in Phase 1** **[Claude]**. The owner chose live prices first.
  The practice exchange (§6) is built so that replay plugs in later without changes.
- Short selling, leverage and margin for equities **[Claude]**: learners can only sell what they hold.
- Languages other than English **[Claude]**
- Any payment or billing.

**Anti-goals (a failure even if it works)**
- **Any real order ever reaching a broker.** The Groww key is used for prices only. The app's code has no
  order-placement call at all. **[owner]**
- Teaching gambling: no profit leaderboards and no "tips" or "buy this now" messages. It must stay education,
  not advice.
- A playground that is unrealistic: free fills at perfect prices, no charges, or limit orders filling at prices
  the market never reached.
- One user seeing another user's data.

## 3. Constraints

| Constraint | Detail |
|---|---|
| Budget | Free tools only, **except** Groww live data, which is paid (reported ₹499/month + GST; the owner confirms on Groww's pricing page). **[owner]** |
| Price data | **One Groww Trade API key, the owner's own account, shared for all users** **[owner]**. Groww's terms on sharing were not found. The owner accepts that risk for a small private group, and the data layer stays swappable for a licensed vendor later. |
| Groww limits (reported, to verify) | Live data about 10 requests/second and 300/minute **in total**. Intraday candle history about 3 months. |
| Hosting | Backend runs **on the owner's Mac for now** **[owner]**. The website is on **Vercel** **[owner]**. Database and login are on **Supabase** **[owner]**. |
| Access | A **public URL**. Privacy comes from login only **[owner]**. Public sign-up is disabled. |
| Market hours | NSE equities 09:15–15:30 IST on trading days. Holidays come from the existing `nsecore` calendar. |
| Security history | The owner's Mac was compromised on 2026-10-22. The owner says it **has since been cleaned** **[owner]**. All new credentials are fresh. Secrets never go in git, chat or the browser. |
| Regulation | Education only, virtual money, a clear disclaimer everywhere. A SEBI circular (May 2024) restricts real-time prices on virtual-trading platforms. The owner has chosen live data for a private circle; revisit before this becomes a product. |
| Code to reuse | `~/Desktop/trade/lib/nsecore.py`: IST clock, NSE calendar, tick rounding, intraday charges, ₹ formatting. Copy it into `Trader-App/engine/`. `~/Desktop/trade/` itself stays untouched. |

## 4. Approaches considered

| | Approach | Trade-off | |
|---|---|---|---|
| **A** | **Python backend on the Mac (FastAPI) + Next.js website on Vercel + Supabase** | Two languages, but it reuses the tested Python trading code. Lessons and login keep working while the Mac sleeps. Moving the backend to a server later does not touch the website. | **Chosen [owner]** |
| B | TypeScript only, with order matching inside Supabase functions | One language, but the Python code would be rewritten. A live feed needs a process that runs all day, which Supabase's short-lived functions can't do, so a Mac process is still needed. | Rejected |
| C | One Python app serving its own simple pages | Simplest, but rich interactive UI (live charts, tours) is harder, and everything goes offline when the Mac sleeps. | Rejected |

## 5. Architecture

```
            Learner's phone / laptop (browser)
               │ HTTPS                      │ WebSocket (live prices, fills)
               ▼                            ▼
   ┌──────────────────────┐      ┌───────────────────────────────┐
   │ Vercel: Next.js web  │      │ Mac: FastAPI backend          │
   │ pages, lessons, quiz │─────▶│  • Price feed (Groww, shared) │
   │ tours, charts        │ API  │  • Practice exchange          │
   └─────────┬────────────┘      │  • Day saver (15:45 IST)      │
             │ Supabase JS       │  reached via Cloudflare Tunnel│
             ▼ (login, reads)    └──────┬──────────────┬─────────┘
   ┌──────────────────────────────┐    │ service key  │ API key (Keychain)
   │ Supabase: Auth + Postgres +  │◀───┘              ▼
   │ Storage (row-level security) │             Groww Trade API
   └──────────────────────────────┘             (prices ONLY)
```

**Who writes what** **[Claude]**
- The **browser** logs in with Supabase and **reads** its own rows directly. Row-level security limits each user
  to their own data.
- **All money-changing actions go through the backend**: placing, modifying and cancelling orders, fills, wallet
  changes and resets. The backend checks the user's Supabase login token and writes with the service key. The
  browser can never write orders or wallet values itself.
- Lessons and quiz answers are written by the browser to the user's own progress rows (low risk).

**Folder layout** **[owner: a new Trader-App folder with git]**
```
Trader-App/
  backend/   FastAPI app: api/, feed/, exchange/, saver/, auth/
  engine/    nsecore.py copied from trade/lib (charges, ticks, IST, calendar)
  web/       Next.js (TypeScript)
  content/   lessons and quizzes (MDX files with sources)
  supabase/  SQL migrations + row-level-security policies
  docs/      this design and later plans
```

## 6. Practice exchange (the heart of Phase 1)

A single engine that every practice order goes through, now and in later phases (replay and robots plug in here).
It must be **deterministic and unit-tested**, in the same style as `paper-trading/test_paper.py`.

**Instruments:** NSE cash equities from a playground universe. The default is **NIFTY 100** **[Claude]**, and the
admin can edit the list. The size is limited by Groww's request rate (§7).

**Products** **[Claude]**
- **MIS (intraday):** squared off automatically at **15:10 IST** at the live price minus slippage, the same
  `flat_by` as the paper-trading robot. No new MIS entries after 15:00.
- **CNC (delivery):** held overnight as holdings. Selling is only possible from holdings, so there is no short
  selling.
- **Corporate actions** **[Claude]:** there's no automatic data source in Phase 1. The admin screen has a manual
  **"Apply split/bonus"** tool (symbol, ratio, date) that adjusts holdings' quantity and average price for every
  user and records it in the audit log. Dividends are ignored, with a note in the Holdings tab. Automatic handling
  comes when a licensed data source arrives.

**Order types** **[Claude]:** Market, Limit, SL (stop-limit), SL-M (stop-market). Validity is DAY. Orders still
open at 15:30 are cancelled.

**Fill rules** (LTP = the last traded price from the feed; the same honest, worst-case approach as the robot):

| Order | Fills when | Fill price |
|---|---|---|
| Market BUY / SELL | on the next feed price **after** the order is received | LTP + 0.05 % (buy) / − 0.05 % (sell), rounded to the ₹0.05 tick against the user |
| Limit BUY | LTP ≤ limit | min(limit, LTP) |
| Limit SELL | LTP ≥ limit | max(limit, LTP) |
| SL-M SELL / BUY | LTP crosses the trigger | then like a Market order at that LTP (a gap fills at the worse price) |
| SL (stop-limit) | LTP crosses the trigger, then becomes a Limit order at its limit price | as Limit |

- Each order fills in full; there are no partial fills in Phase 1 **[Claude]**.
- Prices must respect the ₹0.05 tick. Quantity must be a whole number of at least 1.
- An order that comes in **while the market is closed is rejected** with "Market closed" **[Claude]**. There is
  no after-market order queue in Phase 1.
- If the feed for a symbol is **stale** (no new price for more than 60 seconds during market hours), new orders
  in it are rejected ("Price not live right now"). Pending orders wait **[Claude]**.

**Checks before accepting an order:** enough free cash (order value + estimated charges; Market orders are checked
at the current LTP + 1 % buffer), enough holdings to sell, the symbol is in the universe, market hours, and the
user isn't disabled. Cash is **blocked** while an order is open and released on cancel.

**Charges:**
- **Intraday:** `nsecore.intraday_costs` with the paper-trading config rates (brokerage 0.03 % capped at ₹20 per
  side, STT 0.025 % on the sell side, exchange fees, SEBI fee, stamp duty, GST).
- **Delivery:** the builder adds a delivery-charge function, with STT 0.1 % on both buy and sell, stamp duty
  0.015 % on the buy side, and ₹0 brokerage (a discount-broker style default). Rates go in one config file and are
  labelled "estimated".

**Order lifecycle:** `PENDING → OPEN → FILLED` | `CANCELLED` | `REJECTED` (with a reason). Pending Limit, SL and
SL-M orders can be **modified** (price/qty) or cancelled while OPEN.

**Concurrency** **[Claude]:** one matching loop. Every feed price update for a symbol is checked against that
symbol's open orders, in order-time order. Each fill and its wallet change are written in **one database
transaction**. Order placement is **idempotent** (the browser sends a client order ID).

**When the backend was offline (Mac asleep or off) during market hours** **[owner: catch up from candles, worst case]**
On startup, for every gap in the trading session, the exchange fetches Groww's 1-minute candles for the affected
symbols and replays them in time order, using the robot's honest rules:
- A pending Limit, SL or SL-M order fills in the first missed minute whose high/low reached its price. A Limit order
  fills at its limit price. A stop fills at the worse of its trigger and that minute's open. If one minute touched
  both a user's stop and their limit, the **worse outcome** for the user counts.
- A missed **15:10 MIS square-off** fills at the 15:10 candle's open minus slippage. Missed 15:30 cancellations
  happen as normal.
- Every catch-up fill is marked `source = catch_up`, and the user sees a note: "Filled while the practice exchange was
  offline, using minute prices."
- Outages are recorded in an `outages` table (start, end, symbols caught up). If candles can't be fetched, affected
  orders stay pending and the admin sees an alert.
- Market orders are never accepted while offline, so nothing else needs catching up.

**P&L:** realised (FIFO per symbol) and unrealised (at LTP). Charges are shown per trade and in total.

## 7. Price feed (Groww, prices only)

**Market data provider layer** **[owner: swappable later]**. One interface with three methods:
`get_ltp(symbols)`, `get_quote(symbol)` and `get_intraday_candles(symbol, date, interval)`.
`GrowwProvider` implements it. A licensed vendor would be a second implementation later. **The interface has no
order methods.**

**How prices arrive** **[Claude]** (Groww docs: a live feed allows up to **1,000 subscriptions at a time**, and quote/LTP calls take up to **50 instruments per call**)
- One shared **Groww live feed** connection in the backend, subscribed to the whole playground universe (NIFTY 100 is well under 1,000). That avoids the per-request budget for prices.
- **Fallback** if the feed drops: batch LTP calls of up to 50 symbols each (2 calls for NIFTY 100), every ~3 seconds for symbols with open orders or positions and every ~30 seconds for the rest. That stays well inside ~300 requests a minute. The builder confirms the LTP batch size in the SDK.
- The request budget is shared by **all users together**. No call is made per user.
- The backend pushes prices to browsers over **one WebSocket per user**, sending only the symbols that user is
  watching.
- **1-minute candles for the chart:** today's candles come from Groww's intraday candle endpoint. The current
  minute is built from polled prices.
- **Daily login:** Groww access tokens expire every day at 06:00 IST. → see §17 for how it renews.
- **Key safety:** the key is stored in the **macOS Keychain**, never in `.env`, git, logs or the browser. The admin
  has a **feed kill switch**. If Groww offers scoped or IP-restricted keys, the owner enables them.
- If Groww stops responding: show a "Prices delayed" banner, reject new market orders, and keep pending orders
  waiting.

## 8. Saving traded days **[owner]**

At about **15:45 IST** on trading days, for every (symbol, date) that had at least one practice fill, the backend
fetches that day's 1-minute candles from Groww once. It saves them as one compressed file in a **private Supabase
Storage bucket** `stock-days/YYYY/MM/DD/SYMBOL.json.gz`, **deduplicated** (one file however many users traded it),
and records the file in a `stock_days` table. A trade's review screen then shows the whole day with the user's
entry and exit marked. Expected size is ~5 KB per file, well within the free 1 GB.

## 9. Accounts, invites, roles

- **Supabase Auth**, email + password, **public sign-up disabled**.
- **Invite** **[owner: copy links]:** the admin enters a name and email and clicks *Create invite*. The backend calls
  Supabase's admin `generateLink` (type *invite*), and the admin copies the link and sends it themselves. Links
  expire (default 7 days **[Claude]**).
- **Roles** **[Claude]:** `super_admin` (the owner) and `learner`. A `mentor` role is left for later.
- **First login:** set a password, accept the education-only disclaimer, then **choose a practice amount**: preset
  buttons ₹50,000 / ₹1,00,000 / ₹5,00,000 / ₹10,00,000, or a custom amount between ₹10,000 and ₹1 crore (limits
  set by the admin) **[Claude]**. A short hint suggests "the amount you would really trade".
- **Reset wallet:** the learner picks a new amount. Old orders, positions and P&L are **archived, never deleted**.
  The reset count is shown in the admin screen **[Claude]**. A reset is not allowed while orders are open or
  positions are held (close them first).
- **Delete account:** the admin deletes a user and all their rows go with them (cascade).

## 10. Learning

- **Lessons are MDX files** in `content/lessons/` with front-matter: `title`, `order`, `level`, `minutes`,
  `sources` (list of links), `status: draft | reviewed`. **Only `reviewed` lessons are visible to learners.** The
  owner flips the status after reading **[owner: Claude writes, owner reviews]**.
- **Interactive building blocks** usable inside lessons:
  - `Quiz` (single or multiple choice, with an explanation per answer)
  - `Glossary` term tooltips (one shared glossary file)
  - `TryIt` buttons that open the playground pre-filled
  - `PositionSizeCalculator`
  - `ChargesCalculator`
  - `StaticChart` (a chart drawn from a saved stock-day file or a small bundled sample)
- **Guided tour** (driver.js) **[Claude]:** the first visit to the playground walks through watchlist → stock page →
  buy form → order types → positions → P&L. It can be replayed from the help menu.
- **Phase 1 lesson set** **[Claude]**, 8 core lessons, written as drafts:
  1. What a share and a stock exchange are
  2. How a price moves: buyers, sellers, the order book in simple words
  3. Candles and charts
  4. Order types: Market, Limit, SL, SL-M
  5. Intraday vs delivery (MIS vs CNC)
  6. Charges: why a "small profit" can be a loss
  7. Risk: stop-loss, position size, the 2 % rule
  8. Reward vs risk (1:2, 1:3) and why most beginners lose
- **Changing a lesson's status** **[Claude]:** files start as `draft`. The owner flips a lesson to *reviewed* (or back) **from the admin screen**. The status is stored in a `lesson_status` table, so no code edit or redeploy is needed. The file's front-matter is only the starting value.
- **Progress:** each lesson is *not started → in progress → done*, quiz scores are saved, and the home screen shows
  a simple path map with the next lesson highlighted.

## 11. Admin screen (super admin only)

- **Users:** list, invite, disable/enable, delete, view one user's wallet, orders and progress (read-only), and
  reset a wallet for them.
- **Invites:** pending links with expiry; revoke.
- **Settings:** playground universe list, wallet limits, charge rates, MIS square-off time.
- **Feed health:** Groww status, requests per minute against the limit, last price time, kill switch.
- **Lessons:** each lesson's status (draft/reviewed) and completion counts.
- **Audit log** of admin actions.

## 12. Screens (learner)

```
┌───────────────────────────── Playground (phone) ───┐
│ Wallet ₹1,00,000  Free ₹62,410   Today +₹1,240     │
│ [Watchlist] [Positions] [Orders] [Holdings]        │
│ TCS        ₹3,912.40  +0.8%   ▲                    │
│ RELIANCE   ₹1,402.15  −0.3%   ▼                    │
│ ...                                                │
│ ─────────────── TCS ───────────────                │
│ [1-min chart, today]                               │
│ ( BUY )  ( SELL )                                  │
│ Qty [10]  Type [Limit ▾] Price [3,905.00]          │
│ Product (•) Intraday ( ) Delivery                  │
│ Est. charges ₹18.40 · Needs ₹39,068                │
│ [ Place practice order ]                           │
│ Practice money · education only · not advice       │
└────────────────────────────────────────────────────┘
```
Home (path map + next lesson) · Lesson reader · Playground (above) · Trade detail (day chart with entry/exit,
charges breakdown, "why it filled here") · Wallet & reset · Profile. A **"Market closed"** state shows the next
open time (from the NSE calendar) and links to lessons.

## 13. Data model (Supabase Postgres)

All user tables have `user_id` with a row-level-security policy `user_id = auth.uid()` for reads. Writes to money
tables go through the backend's service key only.

| Table | Key columns |
|---|---|
| `profiles` | id (= auth user), name, role, disabled, created_by, disclaimer_accepted_at |
| `invites` | id, email, name, created_by, expires_at, accepted_at, revoked |
| `wallets` | id, user_id, start_amount, cash, blocked_cash, active, created_at, archived_at |
| `orders` | id, client_order_id (unique per user), user_id, wallet_id, symbol, side, product, type, qty, limit_price, trigger_price, status, reject_reason, placed_at, updated_at |
| `fills` | id, order_id, user_id, wallet_id, price, qty, ltp_at_fill, filled_at |
| `positions` | user_id, wallet_id, symbol, product, qty, avg_price (MIS cleared daily) |
| `holdings` | user_id, wallet_id, symbol, qty, avg_price |
| `trades` | closed round-trips: entry/exit fills, gross, charges (json), net |
| `lesson_progress` | user_id, lesson_slug, status, quiz_score, updated_at |
| `stock_days` | symbol, date, storage_path, bars, saved_at |
| `settings` | key, value (json) |
| `lesson_status` | lesson_slug, status (draft/reviewed), changed_by, changed_at |
| `corporate_actions` | symbol, kind (split/bonus), ratio, ex_date, applied_by, applied_at |
| `audit_log` | actor, action, target, details, at |
| `outages` | started_at, ended_at, symbols, caught_up_at, problems |

## 14. Running on the Mac

- **launchd** services start the backend and the Cloudflare Tunnel at login. While the market is open the backend
  keeps the Mac awake (`caffeinate`). This replaces the Claude scheduled task, which started the robot late.
- **Cloudflare quick tunnel (free)** **[owner]:** its address changes on every restart. At startup the backend
  writes its current address to a public `backend_endpoint` row in Supabase (readable by anyone signed in). The
  Vercel website reads that row before making API or WebSocket calls, and reads it again on connection failure.
  CORS allows only the Vercel site's origin. Login uses the Supabase token in an `Authorization` header (not
  cookies), so a changing backend address doesn't break sessions. A named tunnel on a domain can replace this later
  by changing one setting.
- When the backend is unreachable, the website shows "Practice exchange offline. Lessons still work."
- Logs rotate daily. `GET /health` reports feed and database status.

## 15. Testing

- **Exchange:** pure unit tests for every fill rule, tick rounding, charges, cash blocking, MIS square-off,
  stale-feed rejection and idempotency. A **recorded price stream** lets tests replay a day deterministically.
- **Security:** row-level-security tests (user A cannot read B), and a test that the Groww provider module exposes no
  order or portfolio-changing call.
- **Web:** Playwright end-to-end: accept an invite → set password → choose amount → finish a lesson quiz → place and
  cancel a Limit order (with a fake feed).
- The existing `paper-trading/` keeps running separately and is not touched.

## 16. Owner to-dos (blocking the build, only the owner can do them)

1. Create the **Supabase** project with a fresh login and 2-step login. Put the keys in the backend's `.env` slots
   yourself (never in chat).
2. **Groww Trade API:** confirm the live-data plan and price, subscribe, generate the **API key + secret** and the
   **TOTP (authenticator) secret** on Groww's API page. Store them in the macOS Keychain yourself with the command
   Claude provides (never paste them in chat).
3. **Vercel** account (free). A Cloudflare account is not needed for a quick tunnel; the `cloudflared` program is
   installed on the Mac.
4. Optional: email Groww support asking whether a small private educational group may use one key.

## 17. Groww daily login **[owner: automatic]**

Groww access tokens expire every day at 06:00 IST. At **08:45 IST** on trading days, the backend reads the API key,
secret and TOTP secret from the macOS Keychain, generates the 6-digit code (pyotp) and gets the day's access token.
The token is kept **in memory only**. On failure it retries every 5 minutes, and the admin screen shows "Price feed
not logged in". The TOTP secret is a long-lived credential on the Mac: if the Mac is ever suspected compromised
again, revoke the key and TOTP on Groww first.

## 18. Left to the builder

Exact UI styling and components; the FastAPI and Next.js project structure; migration tooling; chart library
settings (TradingView Lightweight Charts, with its attribution link); the WebSocket message format; exact polling
intervals within the rate limit; the glossary content; lesson wording (reviewed by the owner).
