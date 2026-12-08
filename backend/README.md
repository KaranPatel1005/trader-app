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

## 2. Supabase dashboard settings

Authentication:

- **Sign-ups off** and **anonymous sign-ins off**: people join only by invite.
- **Email link expiry: 86400 s** (one day).
- **JWT signing keys: asymmetric (ES256)**. The backend verifies tokens against the project's
  public keys (JWKS) and rejects any other kind.
- URL configuration: **Site URL** is `WEB_ORIGIN`, and **Redirect URLs** include both
  `WEB_ORIGIN` and `{WEB_ORIGIN}/welcome` (for example `http://localhost:3000` and
  `http://localhost:3000/welcome`).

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
`{WEB_ORIGIN}/welcome`, which arrives with the web app (Plan 4). So run bootstrap only when you
are ready to open the link; if it lapses, or you ran it too early, run it again with `--again`
to re-issue a fresh link for the same pending invite.

## 5. Run the server

```sh
uv run python -m backend.main
```

Serves on `http://127.0.0.1:8000`; `GET /health` shows the database, catch-up and feed state.
Startup refuses to run without `DATABASE_URL`, `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. After a
restart the exchange first catches up on the minutes it missed (from minute candles) and refuses
orders until it has; the feed loop retries that every 60 s while the feed is switched on.

### Off-hours practice: `DEV_CLOCK_START`

`DEV_CLOCK_START=2026-12-08T10:00:00+05:30` runs the clock from that IST moment (it must include
`+05:30`), so the market is open at any hour. The saved state then carries practice-clock
times, so later real starts either refuse (the real clock is before the saved state) or replay a
false gap; use a scratch database, never the real one. It also turns on the API docs
(`/docs`, `/redoc`, `/openapi.json`), which are off otherwise.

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
