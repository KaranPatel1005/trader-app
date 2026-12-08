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

Prints a one-time sign-in link and its expiry; open it in your browser. If the link lapses, run
it again with `--again` for a fresh one.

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
`+05:30`), so the market is open at any hour. Use it **only against a scratch database**, never
the real one: the exchange saves its state with the moved time, and later starts on the real
clock would refuse to run (the clock would be before the saved state) and learners would see
fills from practice hours that never happened.

## Running the tests

```sh
uv run pytest -q -W error
```

`TEST_DATABASE_URL` must be a **second, empty** Supabase project (or an empty local Postgres),
**never the real one**. The tests refuse to run if it equals `DATABASE_URL` or already holds
data, and roll back everything they write.
