# Phase 1 — Plan Roadmap

Spec: `docs/superpowers/specs/2026-12-07-phase1-design.md` (approved 2026-12-07).

The spec covers five subsystems, so it is split into five plans. Each one ends with working, tested software,
and each is written only after the one before it is built, so it can use real interface names.

| # | Plan | Delivers | Needs from owner |
|---|---|---|---|
| **1** | **Practice exchange engine** (`2026-12-07-phase1-plan1-practice-exchange.md`) | Pure Python order matching, charges, cash and share blocking, MIS square-off, catch-up from candles, recorded-day test. No network, no database. | nothing |
| 2 | Supabase schema + backend API | SQL migrations, row-level security, FastAPI routes (orders, wallets, invites, admin), saving engine changes in one transaction, WebSocket, with a **fake price feed** | Supabase project + keys in `.env` |
| 3 | Groww feed + operations | `GrowwProvider` (prices only), daily TOTP login, feed → engine, catch-up on startup, 15:45 day saver, launchd, Cloudflare quick tunnel + `backend_endpoint` | Groww plan, key, secret, TOTP secret in Keychain |
| 4 | Web app (Next.js on Vercel) | Invite accept, set password, disclaimer, choose amount, playground, orders/positions/holdings, trade detail, admin screens, guided tour | Vercel account |
| 5 | Learning content | 8 MDX lessons (draft) with sources, quiz/glossary/calculator blocks, path map, lesson status from admin | Owner reviews each lesson |
