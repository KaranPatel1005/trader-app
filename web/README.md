# Trader School web app

Next.js 16.5.1 (App Router, TypeScript), generated with create-next-app.

## Setup

```bash
npm install
cp .env.example .env.local   # fill in the three NEXT_PUBLIC_* values
npm run dev                  # http://localhost:3000
npm run check                # lint, typecheck and unit tests
```

Practice money, education only. This app never calls a broker.

## End-to-end tests

```bash
npx playwright install chromium   # once
npm run e2e
```

The tests run against a mocked world (`e2e/fixtures.ts`): Supabase, the practice exchange and
its live socket are answered inside the browser from an in-memory model, on `*.test` hosts. They
need no secrets and never touch a real Supabase project or backend; any other request that
tries to leave the machine is blocked and fails the test.

Playwright starts two dev servers itself and never reuses one already running (one started by
hand may point at a real project), so ports 3000 and 3001 must be free:

- `:3000` with `NEXT_PUBLIC_BACKEND_URL=http://backend.test`: the journey and admin specs.
- `:3001` without it, so the backend address comes from the `backend_endpoint` row as in
  production: `resilience.spec.ts`. It builds into `.next/e2e-endpoint` (`NEXT_DIST_DIR`),
  because Next allows one dev server per build folder.

The real wiring (Supabase, the tunnel, the backend) is covered by the first-day checklist below.

## Deploy to Vercel (owner, once)

You do every step yourself. Keys and addresses go only into the Vercel and Supabase dashboards
and `~/TraderApp/.env`, never into a chat, an issue, a commit or this file.

1. **Create the Vercel project.** Import this repository in Vercel and set the **Root
   Directory** to `web/`. Vercel detects Next.js; keep its build settings.
2. **Set the two browser settings yourself**, in the project's Settings > Environment
   Variables, for Production (and Preview if you use it):
   - `NEXT_PUBLIC_SUPABASE_URL`: Supabase > Project Settings > API, `https://PROJECT_REF.supabase.co`.
   - `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`: the `sb_publishable_...` key (public by design).

   **Never set `NEXT_PUBLIC_BACKEND_URL` in production.** Without it the site reads the
   backend's current tunnel address from `backend_endpoint`, which the backend rewrites after
   every tunnel restart (`backend/README.md`, section 10). Never add the secret key,
   `DATABASE_URL` or any Groww value to Vercel. Redeploy after changing a variable: the
   `NEXT_PUBLIC_*` values are built into the site.
3. **Point Supabase Auth at the site.** Supabase > Authentication > URL Configuration: set the
   **Site URL** to the Vercel address (e.g. `https://<your-project>.vercel.app`) and add both
   `<address>` and `<address>/welcome` to **Redirect URLs**. Invite links land on `/welcome`;
   if it is missing, Supabase falls back to the Site URL and the invite fails.
4. **Let the backend accept the site.** In `~/TraderApp/.env`, set `WEB_ORIGIN` to the Vercel
   address (scheme and host only, no trailing slash), then restart the service:

   ```sh
   launchctl kickstart -k gui/$(id -u)/com.traderapp.backend
   ```

   CORS and the live socket allow only `WEB_ORIGIN`, so a mismatch shows as the offline banner.
5. **Invite yourself.** From `~/TraderApp`:

   ```sh
   uv run python -m backend.bootstrap_admin --email you@example.com --name "Your Name"
   ```

   It prints a one-time link (valid 24 hours). Open it on your phone: it lands on `/welcome`,
   where you set your password. If it lapsed, run it again with `--again`.
6. **First-day checklist**, on the phone, against the real backend:
   - [ ] Sign in with the new password; the disclaimer, then the amount picker appear.
   - [ ] Open the playground, place a **Limit** order away from the price, see it **OPEN** in
         the Orders tab, cancel it and see **CANCELLED**.
   - [ ] Open **Admin > Feed** and see the feed page (provider, last tick, request counts).
   - [ ] The footer `Practice money · education only · not advice` shows on every page.
