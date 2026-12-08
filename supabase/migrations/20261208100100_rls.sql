-- Row-level security and grants. Learners (role authenticated) read their own rows and the
-- shared reference tables, and write only their lesson progress. anon gets nothing. The backend
-- writes everything else with its own database role.

alter table public.profiles enable row level security;
alter table public.invites enable row level security;
alter table public.wallets enable row level security;
alter table public.orders enable row level security;
alter table public.fills enable row level security;
alter table public.positions enable row level security;
alter table public.holdings enable row level security;
alter table public.trades enable row level security;
alter table public.lesson_progress enable row level security;
alter table public.stock_days enable row level security;
alter table public.settings enable row level security;
alter table public.lesson_status enable row level security;
alter table public.corporate_actions enable row level security;
alter table public.audit_log enable row level security;
alter table public.outages enable row level security;
alter table public.exchange_state enable row level security;
alter table public.backend_endpoint enable row level security;

-- Start from nothing, then grant back only what learners need.
revoke all on all tables in schema public from anon, authenticated;
grant select on public.profiles, public.wallets, public.orders, public.fills, public.positions,
  public.holdings, public.trades, public.lesson_progress, public.stock_days, public.settings,
  public.lesson_status, public.backend_endpoint to authenticated;
grant insert, update on public.lesson_progress to authenticated;
revoke all on all sequences in schema public from anon, authenticated;

-- Objects created later by the role running the migrations start locked. (Default privileges
-- belong to that role; on Supabase it is postgres, which owns these tables.)
alter default privileges in schema public revoke all on tables from anon, authenticated;
alter default privileges in schema public revoke all on sequences from anon, authenticated;
alter default privileges in schema public revoke all on functions from anon, authenticated;
revoke execute on all functions in schema public from public, anon, authenticated;
-- PUBLIC's execute on new functions is a global default, which a per-schema default cannot
-- take away, so this one is not limited to schema public. Every function a later migration
-- creates as postgres therefore starts with no execute for anon, authenticated or public:
-- that migration must grant execute explicitly (see backend/README.md, Future migrations).
alter default privileges revoke execute on functions from public;

create policy profiles_select_own on public.profiles
  for select to authenticated using (id = (select auth.uid()));

create policy wallets_select_own on public.wallets
  for select to authenticated using (user_id = (select auth.uid()));
create policy orders_select_own on public.orders
  for select to authenticated using (user_id = (select auth.uid()));
create policy fills_select_own on public.fills
  for select to authenticated using (user_id = (select auth.uid()));
create policy positions_select_own on public.positions
  for select to authenticated using (user_id = (select auth.uid()));
create policy holdings_select_own on public.holdings
  for select to authenticated using (user_id = (select auth.uid()));
create policy trades_select_own on public.trades
  for select to authenticated using (user_id = (select auth.uid()));

create policy lesson_progress_select_own on public.lesson_progress
  for select to authenticated using (user_id = (select auth.uid()));
create policy lesson_progress_insert_own on public.lesson_progress
  for insert to authenticated with check (user_id = (select auth.uid()));
create policy lesson_progress_update_own on public.lesson_progress
  for update to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));

create policy stock_days_select_all on public.stock_days
  for select to authenticated using (true);
create policy settings_select_all on public.settings
  for select to authenticated using (true);
create policy lesson_status_select_all on public.lesson_status
  for select to authenticated using (true);
create policy backend_endpoint_select_all on public.backend_endpoint
  for select to authenticated using (true);

-- No policies on invites, corporate_actions, audit_log, outages or exchange_state: with RLS on
-- and no policy, only roles that bypass RLS (the backend) can read or write them.
