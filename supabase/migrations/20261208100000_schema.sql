-- Phase 1 schema. Money numeric(14,2), prices numeric(12,2), average prices numeric(14,4).
-- Every user_id references auth.users and is deleted with its user.

create table public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  name text not null,
  email text,
  role text not null default 'learner' check (role in ('super_admin', 'learner')),
  disabled bool not null default false,
  created_by uuid references auth.users (id) on delete set null,
  disclaimer_accepted_at timestamptz,
  created_at timestamptz not null default now()
);

-- user_id is set null (not cascade) so a revoked invite survives deleting its auth user.
create table public.invites (
  id uuid primary key default gen_random_uuid(),
  email text not null,
  name text not null,
  role text not null default 'learner' check (role in ('super_admin', 'learner')),
  user_id uuid references auth.users (id) on delete set null,
  created_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  accepted_at timestamptz,
  revoked bool not null default false
);
create unique index invites_open_email_uniq on public.invites (lower(email))
  where not revoked and accepted_at is null;

create table public.wallets (
  id uuid primary key,
  user_id uuid not null references auth.users (id) on delete cascade,
  start_amount numeric(14,2),
  cash numeric(14,2),
  blocked_cash numeric(14,2),
  active bool not null default true,
  created_at timestamptz not null default now(),
  archived_at timestamptz
);
create unique index wallets_one_active_per_user on public.wallets (user_id) where active;

create table public.orders (
  id uuid primary key,
  client_order_id text not null,
  user_id uuid not null references auth.users (id) on delete cascade,
  wallet_id uuid not null references public.wallets (id) on delete cascade,
  symbol text,
  side text check (side in ('BUY', 'SELL')),
  product text check (product in ('MIS', 'CNC')),
  type text check (type in ('MARKET', 'LIMIT', 'SL', 'SL-M')),
  qty int not null check (qty >= 0),
  limit_price numeric(12,2),
  trigger_price numeric(12,2),
  status text not null check (status in ('OPEN', 'FILLED', 'CANCELLED', 'REJECTED')),
  reject_reason text,
  triggered bool not null,
  blocked_cash numeric(14,2),
  square_off bool not null,
  seq bigint not null,
  placed_at timestamptz not null,
  updated_at timestamptz not null
);
create unique index orders_user_client_uniq on public.orders (user_id, client_order_id)
  where not square_off;
create index orders_user_placed_idx on public.orders (user_id, placed_at desc);

create table public.fills (
  id uuid primary key,
  order_id uuid not null references public.orders (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  wallet_id uuid not null references public.wallets (id) on delete cascade,
  symbol text not null,
  side text check (side in ('BUY', 'SELL')),
  product text check (product in ('MIS', 'CNC')),
  qty int not null check (qty > 0),
  price numeric(12,2),
  ltp_at_fill numeric(12,2),
  charges jsonb not null,
  source text not null check (source in ('live', 'catch_up')),
  filled_at timestamptz not null
);
create index fills_user_filled_idx on public.fills (user_id, filled_at desc);

create table public.positions (
  wallet_id uuid references public.wallets (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  symbol text,
  qty int not null check (qty > 0),
  avg_price numeric(14,4),
  updated_at timestamptz not null default now(),
  primary key (wallet_id, symbol)
);

create table public.holdings (
  wallet_id uuid references public.wallets (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  symbol text,
  qty int not null check (qty > 0),
  avg_price numeric(14,4),
  updated_at timestamptz not null default now(),
  primary key (wallet_id, symbol)
);

-- buy_fill_id is the engine's lot id as text: a lot saved before it existed carries "", so it
-- cannot be a uuid foreign key.
create table public.trades (
  id uuid primary key,
  user_id uuid not null references auth.users (id) on delete cascade,
  wallet_id uuid references public.wallets (id) on delete cascade,
  symbol text,
  product text check (product in ('MIS', 'CNC')),
  qty int,
  buy_price numeric(12,2),
  sell_price numeric(12,2),
  buy_charges numeric(14,2),
  sell_charges numeric(14,2),
  charges jsonb,
  gross numeric(14,2),
  net numeric(14,2),
  sell_fill_id uuid not null references public.fills (id) on delete cascade,
  buy_fill_id text not null,
  opened_at timestamptz not null,
  closed_at timestamptz not null
);
create index trades_user_closed_idx on public.trades (user_id, closed_at desc);

create table public.lesson_progress (
  user_id uuid not null references auth.users (id) on delete cascade,
  lesson_slug text check (lesson_slug ~ '^[a-z0-9-]{1,80}$'),
  status text not null check (status in ('not_started', 'in_progress', 'done')),
  quiz_score numeric(5,2) check (quiz_score between 0 and 100),
  updated_at timestamptz not null default now(),
  primary key (user_id, lesson_slug)
);

create table public.stock_days (
  symbol text,
  day date,
  storage_path text not null,
  bars int not null,
  saved_at timestamptz not null default now(),
  primary key (symbol, day)
);

create table public.settings (
  key text primary key,
  value jsonb not null,
  updated_by uuid references auth.users (id) on delete set null,
  updated_at timestamptz not null default now()
);

create table public.lesson_status (
  lesson_slug text primary key check (lesson_slug ~ '^[a-z0-9-]{1,80}$'),
  status text not null check (status in ('draft', 'reviewed')),
  changed_by uuid references auth.users (id) on delete set null,
  changed_at timestamptz not null default now()
);

create table public.corporate_actions (
  id bigint generated always as identity primary key,
  symbol text not null,
  kind text not null check (kind in ('split', 'bonus')),
  ratio_num int not null,
  ratio_den int not null,
  ex_date date not null,
  applied_by uuid references auth.users (id) on delete set null,
  applied_at timestamptz not null default now()
);

create table public.audit_log (
  id bigint generated always as identity primary key,
  actor uuid references auth.users (id) on delete set null,
  action text not null,
  target text,
  details jsonb not null default '{}',
  at timestamptz not null default now()
);

create table public.outages (
  id bigint generated always as identity primary key,
  started_at timestamptz not null,
  ended_at timestamptz not null,
  symbols text[] not null default '{}',
  caught_up_at timestamptz,
  problems text
);

create table public.exchange_state (
  id int primary key check (id = 1),
  version int not null,
  state jsonb not null,
  saved_at timestamptz not null
);

create table public.backend_endpoint (
  id int primary key check (id = 1),
  url text not null,
  updated_at timestamptz not null default now()
);
