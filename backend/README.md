# Backend runbook

The practice exchange server: FastAPI on `127.0.0.1:8000`, Postgres on Supabase, a price feed
(the deterministic fake one for now). Practice only: no code path places a real order.

## 1. Fill in `.env`

Copy `.env.example` to `.env` (it is gitignored) and replace the placeholders **yourself**, in
your editor. Never paste a key, a password or a connection string into a chat, an issue or a
commit; if one leaks, rotate it in the Supabase dashboard.

- `DATABASE_URL`: Supabase > Connect > **Session pooler** connection string (port 5432).
- `SUPABASE_URL`: Project Settings > API, `https://PROJECT_REF.supabase.co`.
- `SUPABASE_SECRET_KEY`: Project Settings > API Keys, the `sb_secret_...` key. Server only.
- `WEB_ORIGIN`: the website's address, e.g. `http://localhost:3000`.
- Optional: `PUBLIC_URL` (the backend's public address, recorded at startup) and
  `DEV_CLOCK_START` (see below).
- Optional: `FEED` (`fake` by default; `groww` for real prices, see section 7) and `LOG_DIR`
  (default `~/Library/Logs/TraderApp`; if set, an absolute path or one starting with `~/`).

## 2. Supabase dashboard settings

Authentication:

- **Sign-ups off** and **anonymous sign-ins off**: people join only by invite.
- **Email link expiry: 86400 s** (one day).
- **JWT signing keys: asymmetric (ES256)**. The backend verifies tokens against the project's
  public keys (JWKS) and rejects any other kind.
- URL configuration: **Site URL** is `WEB_ORIGIN`, and **Redirect URLs** include both
  `WEB_ORIGIN` and `{WEB_ORIGIN}/welcome` (for example `http://localhost:3000` and
  `http://localhost:3000/welcome`). For the deployed site, `WEB_ORIGIN` is the Vercel address:
  follow the deploy runbook in [`web/README.md`](../web/README.md) (steps 3 and 4).

## 3. Create the tables

```sh
uv run python -m backend.db.migrate
```

Applies `supabase/migrations/*.sql` once each, in order, and prints what it applied.

## 4. Invite yourself as super_admin

```sh
uv run python -m backend.bootstrap_admin --email you@example.com --name "Your Name"
```

Prints a one-time sign-in link and the invite's expiry. The **link itself is valid for 24 hours**
(the Supabase email link expiry above), not for the invite's 7 days, and it lands on
`{WEB_ORIGIN}/welcome`, the web app's set-password page (deploy it first: see the runbook in
[`web/README.md`](../web/README.md), step 5). So run bootstrap only when you
are ready to open the link; if it lapses, or you ran it too early, run it again with `--again`
to re-issue a fresh link for the same pending invite.

## 5. Run the server

```sh
uv run python -m backend.main
```

Serves on `http://127.0.0.1:8000`. It binds the port before anything else starts, so if the port
is taken (the installed service, or another dev server) it exits at once, before it touches the
database or logs in to Groww.

**Dev runs never share the real database.** The installed services (section 9) and the tunnel use
the database in `~/TraderApp/.env`. A dev server from `~/Desktop/Trader-App` with the fake feed
would catch up and fill real learners' orders at fake prices, and the always-on tunnel forwards
`127.0.0.1:8000` to the public address, so learners would reach it. Before running a backend
from `~/Desktop/Trader-App`:

- point `~/Desktop/Trader-App/.env` (`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`) at a
  scratch Supabase project, never the one the services use; and
- stop **both** agents, not just the backend: `uv run python ops/install_services.py --uninstall`
  from `~/TraderApp` (install them again afterwards with section 9).

The public `GET /health` returns only `status`, `db`,
`catching_up`, `delayed`, `provider` and `calendar_warning`; the full feed state (login, live
feed, request counts) is admin-only at `GET /admin/feed`.
Startup refuses to run without `DATABASE_URL`, `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. After a
restart the exchange first catches up on the minutes it missed (from minute candles) and refuses
orders until it has; the feed loop retries that every 60 s while the feed is switched on.

### Off-hours practice: `DEV_CLOCK_START`

`DEV_CLOCK_START=2026-12-08T10:00:00+05:30` runs the clock from that IST moment (it must include
`+05:30`), so the market is open at any hour. The saved state then carries practice-clock
times, so later real starts either refuse (the real clock is before the saved state) or replay a
false gap; use a scratch database, never the real one. It also turns on the API docs
(`/docs`, `/redoc`, `/openapi.json`), which are off otherwise.

## 6. Deploy checkout (owner, once)

macOS privacy protection blocks launchd agents from reading `~/Desktop`, `~/Documents` and
`~/Downloads`, so the installed services run from a separate checkout, `~/TraderApp`.
Development and the tests stay in `~/Desktop/Trader-App`; the installer refuses a checkout
under those three folders.

```sh
git clone -b main ~/Desktop/Trader-App ~/TraderApp
cd ~/TraderApp && uv sync --frozen
```

- `-b main`: the deploy checkout always runs `main`, whatever branch the Desktop checkout is on.
- Create `~/TraderApp/.env` **yourself**: it is gitignored, so the clone does not carry it. It
  holds the production `DATABASE_URL`, `SUPABASE_URL` and `SUPABASE_SECRET_KEY`, and
  `FEED=groww` (section 7). Once the services run, the Desktop `.env` must point at a scratch
  database instead (section 5). The installer refuses a missing `.env`, a missing one of those
  three settings, and a `FEED` other than `groww` (unless given `--allow-fake`).
- Run the migrations (section 3) and the services (section 9) from `~/TraderApp`.
- To update later (merge to `main` in the Desktop checkout first):

  ```sh
  git -C ~/TraderApp checkout main
  git -C ~/TraderApp pull --ff-only
  cd ~/TraderApp && uv run python -m backend.db.migrate     # applies any new migration
  launchctl kickstart -k gui/$(id -u)/com.traderapp.backend
  ```

  If the update changed `ops/launchd/` or `ops/install_services.py`, run the installer again
  (section 9) instead of the `kickstart`.

## 7. Groww (owner, once)

These steps follow spec §16. No secret ever goes into a chat, a file or a command line.

1. Subscribe to Groww's live-data plan.
2. On Groww's Trade API page, generate the **TOTP token** and the **TOTP secret**.
3. Store each one in the macOS Keychain:

   ```sh
   security add-generic-password -U -s trader-app.groww -a totp_token -w
   security add-generic-password -U -s trader-app.groww -a totp_secret -w
   ```

   With `-w` given last and no value, `security` prompts for it, so the secret never sits in
   your shell history.
4. Check it is there (no `-w`, so this prints metadata only, never the value):

   ```sh
   security find-generic-password -s trader-app.groww -a totp_token
   security find-generic-password -s trader-app.groww -a totp_secret
   ```

5. Set `FEED=groww` in `~/TraderApp/.env`. `DEV_CLOCK_START` must be unset: the settings refuse
   the pair, and the installer refuses `DEV_CLOCK_START`.

Notes:

- **A rejected token.** When Groww rejects the access token (error code `401`, `403` or
  `GA005`), or after 3 Groww errors in a row, the backend drops the token and tries a new login
  on the 5-minute retry schedule. If logins keep failing, regenerate the TOTP pair on Groww and
  store both again with the commands in step 3 (`-U` replaces the old items).
- **If the Mac is ever suspected compromised:** revoke the TOTP pair on Groww **first**, then
  remove the Keychain items:

  ```sh
  security delete-generic-password -s trader-app.groww -a totp_token
  security delete-generic-password -s trader-app.groww -a totp_secret
  ```

- Any program running as your user can read these two items without a prompt. Lock the Mac when
  you are away. If Groww offers IP restriction or a data-only scope, turn it on (spec §7).
- The admin feed switch (`feed_enabled`) stops every use of the Groww key at once, with no
  restart.

## 8. What happens each day

Times are IST, on NSE trading days.

- **08:25** the backend starts keep-awake (`caffeinate`), so the Mac does not sleep.
- **08:45** the backend logs in to Groww. On failure it retries every 5 minutes, and the admin
  feed screen shows "Price feed not logged in".
- **09:15-15:30** the live feed runs, with batch-LTP polling as the fallback. "Prices delayed"
  means no price has arrived for 60 s.
- **15:45** the day saver stores each traded symbol's minutes.
- **16:00** the Mac is allowed to sleep again (up to 16:30 if the day saver is still busy).

Keep-awake only stops a Mac that is awake from sleeping:

- To wake a sleeping Mac, set `sudo pmset repeat wake MTWRF 08:30:00` (optional). The rule is
  "wake time ≥ 08:25", so the wake lands inside the keep-awake window. `pmset repeat` **replaces**
  any existing repeat schedule: check first with `pmset -g sched`.
- **Keep the lid open.** Keep-awake (`caffeinate -i`) only stops idle sleep: a closed lid sleeps
  the Mac even on power, unless an external display, keyboard and power are connected (clamshell
  mode). A sleeping Mac has no prices, no polling, no tunnel and no 15:45 day save (the save
  catches up after it wakes).
- The Mac must stay logged in. launchd agents start at login, and FileVault rules out automatic
  login, so after a reboot log in before 08:25.

## 9. Services

Two launchd agents run as you: `com.traderapp.backend` (the server, from `~/TraderApp`) and
`com.traderapp.tunnel` (a Cloudflare quick tunnel to `127.0.0.1:8000`). Both restart if they
exit.

```sh
brew install cloudflared                                  # once
cd ~/TraderApp
uv run python ops/install_services.py --dry-run           # prints both plists, changes nothing
uv run python ops/install_services.py                     # installs and starts both
launchctl kickstart -k gui/$(id -u)/com.traderapp.backend  # restart the backend
uv run python ops/install_services.py --uninstall         # stops both and removes the plists
```

- The installer writes `~/Library/LaunchAgents/com.traderapp.*.plist`, loads them, and prints each
  agent's state line. It fails loudly if an agent does not load. It prints no setting except
  `LOG_DIR`; the plists hold no secrets.
- **Logs** are in `LOG_DIR` (default `~/Library/Logs/TraderApp`), outside the repo:
  - `backend.log`: rotated at midnight, 14 days kept, with tokens and keys redacted.
  - `launchd-backend.log` and `tunnel.log` (the agents' raw output): copied to a dated file and
    emptied once a day, 7 days kept.
- **Shutdown waits.** On stop the backend gives its other jobs 2 s, and the feed loop up to 10 s
  in all to finish its step. It never cuts a step short: if the step is still running then, the
  shutdown save is skipped, so the last saved state stays consistent. It then saves and closes
  the database. The backend plist's `ExitTimeOut` is 20 s, so launchd waits that long before
  killing it.

## 10. Public address

Every tunnel restart gets a new `*.trycloudflare.com` address. The backend reads it from the
tunnel's local metrics (`127.0.0.1:20241`) and writes `https://<name>.trycloudflare.com` to
`backend_endpoint` within 30 s, where the web app picks it up. `WEB_ORIGIN` must be the Vercel
site's address. With `PUBLIC_URL` set (a later named tunnel), that is written once at startup
instead.

## 11. First live check

The manual smoke test for the first trading day:

- After 09:16, `GET /health` shows `provider = "groww"` and `delayed = false`.
- The admin feed screen (`GET /admin/feed`) shows `login.logged_in = true` and
  `live.connected = true`, and `requests_last_minute` stays under 250.
- After 15:50, a `stock_days` row exists for each traded symbol.

## Removing a user (what is kept)

`DELETE /admin/users/{id}` takes the user out of the practice exchange, disables their profile,
cancels their open orders, and then deletes their Supabase account. Deleting the account also
deletes their profile, wallets, orders, fills, positions, holdings, trades and lesson progress.

**Owner decision (kept on purpose):** the deleted user's **email and name stay** in two places,
as a record of who was invited and what the admins did:

- `invites`: the invite row keeps `email` and `name`; only its `user_id` becomes empty.
- `audit_log`: `invite.create` rows keep the email and name in `details`, and every row that
  targets the user keeps their id in `target`. Rows they performed as an admin lose only `actor`.

Nothing scrubs these on removal. To erase a person completely (for example on their request),
delete their `invites` rows and the matching `audit_log` rows by hand in the Supabase SQL editor.

## Future migrations

The first migrations take every privilege on new objects in `public` away from `anon` and
`authenticated`, and execute on new functions away from `PUBLIC` everywhere. So a function a
later migration creates (as `postgres`) starts with **no execute for anon, authenticated or
public**: grant exactly what it needs in the same migration (for example
`grant execute on function public.f(uuid) to authenticated;`), and likewise for new tables
(`grant select ... to authenticated;` plus a row-level security policy). Never edit an applied
migration file: `backend.db.migrate` checks each file's checksum and refuses a changed one.

## Running the tests

```sh
uv run pytest -q -W error
```

`TEST_DATABASE_URL` must be a **second, empty** Supabase project (or an empty local Postgres),
**never the real one**. The tests refuse to run if it equals `DATABASE_URL` or already holds
data, and roll back everything they write.
