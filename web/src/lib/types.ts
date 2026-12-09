// Shared shapes. Field names are the database column names (supabase/migrations), so a row
// read from Supabase, a backend JSON answer and a live event all look the same. Numeric
// columns may arrive from Supabase as strings: toNum() is applied in one place, fromRow()
// and the normalizers below.

export type Side = "BUY" | "SELL";
export type Product = "MIS" | "CNC";
export type OrderType = "MARKET" | "LIMIT" | "SL" | "SL-M";
export type OrderStatus = "OPEN" | "FILLED" | "CANCELLED" | "REJECTED";
export type Role = "super_admin" | "learner";

/** profiles. The backend's User carries a subset (id, email, name, role, disabled, disclaimer). */
export type Profile = {
  id: string;
  name: string | null;
  email: string | null;
  role: Role;
  disabled: boolean;
  disclaimer_accepted_at: string | null;
  created_by?: string | null;
  created_at?: string;
};

export type Order = {
  id: string;
  client_order_id: string;
  user_id: string;
  wallet_id: string;
  symbol: string;
  side: Side;
  product: Product;
  type: OrderType;
  qty: number;
  limit_price: number | null;
  trigger_price: number | null;
  status: OrderStatus;
  reject_reason: string | null;
  triggered: boolean;
  blocked_cash: number;
  square_off: boolean;
  seq: number;
  placed_at: string;
  updated_at: string;
};

export type Fill = {
  id: string;
  order_id: string;
  user_id: string;
  wallet_id: string;
  symbol: string;
  side: Side;
  product: Product;
  qty: number;
  price: number;
  ltp_at_fill: number;
  charges: Record<string, number>;
  source: "live" | "catch_up";
  filled_at: string;
};

/** wallets, plus free_cash (cash - blocked_cash) that the backend adds. */
export type Wallet = {
  id: string;
  user_id?: string;
  start_amount?: number;
  cash: number;
  blocked_cash: number;
  free_cash?: number;
  active?: boolean;
  created_at?: string;
  archived_at?: string | null;
};

/** positions (MIS). A live event with qty 0 means the position closed. */
export type Position = {
  wallet_id: string;
  user_id?: string;
  symbol: string;
  qty: number;
  avg_price: number;
  updated_at?: string;
};

/** holdings (CNC): same shape as Position. */
export type Holding = Position;

export type Trade = {
  id: string;
  user_id: string;
  wallet_id: string;
  symbol: string;
  product: Product;
  qty: number;
  buy_price: number;
  sell_price: number;
  buy_charges: number;
  sell_charges: number;
  /** {buy, sell, total}; absent on a live trade event. */
  charges?: Record<string, number>;
  gross: number;
  net: number;
  sell_fill_id: string;
  buy_fill_id: string;
  opened_at: string;
  closed_at: string;
};

export type WalletLimits = { min: number; max: number; presets: number[] };

/** GET /me */
export type Me = {
  profile: Profile;
  wallet: Wallet | null;
  reset_count: number;
  wallet_limits: WalletLimits;
};

export type MarketQuote = { symbol: string; ltp: number | null; at: string | null; stale: boolean };

/** GET /market */
export type MarketSnapshot = {
  open: boolean;
  next_open: string | null;
  universe: MarketQuote[];
  delayed: boolean;
};

/** GET /market/{symbol}/candles and GET /days/{symbol}/{day} */
export type Candle = { t: string; o: number; h: number; l: number; c: number };

/** POST /orders/preview: charges is this leg's total; needs is the cash a BUY needs. */
export type Preview = { ok: boolean; reason: string | null; charges: number; needs: number };

/** GET /health (public). */
export type Health = {
  status: "ok" | "degraded";
  db: boolean;
  catching_up: boolean;
  delayed: boolean;
  provider: string;
  calendar_warning: string | null;
};

export type OrderRequest = {
  client_order_id: string;
  symbol: string;
  side: Side;
  product: Product;
  type: OrderType;
  qty: number;
  limit_price?: number | null;
  trigger_price?: number | null;
};
export type PreviewRequest = Omit<OrderRequest, "client_order_id">;
export type OrderPatch = { qty?: number; limit_price?: number | null; trigger_price?: number | null };

/** GET /admin/users: the profile columns plus the active wallet and counts. */
export type AdminUserSummary = Profile & {
  active_wallet: { cash: number; start_amount: number; free_cash: number } | null;
  reset_count: number;
  open_orders: number;
};

export type LessonProgress = {
  user_id: string;
  lesson_slug: string;
  status: "not_started" | "in_progress" | "done";
  quiz_score: number | null;
  updated_at: string;
};

/** GET /admin/users/{id} */
export type AdminUserDetail = {
  profile: Profile;
  wallets: Wallet[];
  orders: Order[];
  positions: Position[];
  holdings: Holding[];
  lesson_progress: LessonProgress[];
};

/** invites, plus `expired` that the backend adds. */
export type Invite = {
  id: string;
  email: string;
  name: string;
  role: Role;
  user_id: string | null;
  created_by: string | null;
  created_at: string;
  expires_at: string;
  accepted_at: string | null;
  revoked: boolean;
  expired: boolean;
};

/** GET /admin/feed */
export type FeedStatus = {
  enabled: boolean;
  provider: string;
  last_tick_at: string | null;
  ticks_last_minute: number;
  requests_last_minute: number;
  request_limit_per_minute: number;
  stale_symbols: string[];
  delayed: boolean;
  login: unknown;
  live: unknown;
};

export type AuditRow = {
  id: number;
  actor: string | null;
  action: string;
  target: string | null;
  details: Record<string, unknown>;
  at: string;
};

export type Outage = {
  id: number;
  started_at: string;
  ended_at: string;
  symbols: string[];
  caught_up_at: string | null;
  problems: string | null;
};

export type CorporateActionRequest = {
  symbol: string;
  kind: "split" | "bonus";
  ratio_num: number;
  ratio_den: number;
  ex_date: string;
};

// ---- live events (backend/events.py and backend/api/ws.py) ----------------------------------

export type PriceEvent = { type: "price"; symbol: string; ltp: number; at: string };
export type FeedEvent = { type: "feed"; delayed: boolean };
export type WatchingEvent = { type: "watching"; symbols: string[] };
export type OrderEvent = { type: "order"; order: Order };
/** `note` is set on a catch-up fill: show it as given. */
export type FillEvent = { type: "fill"; fill: Fill; note?: string };
export type WalletEvent = {
  type: "wallet";
  wallet: { id: string; cash: number; blocked_cash: number; free_cash: number };
};
export type PositionEvent = {
  type: "position";
  wallet_id: string;
  symbol: string;
  qty: number;
  avg_price: number;
};
export type HoldingEvent = Omit<PositionEvent, "type"> & { type: "holding" };
export type TradeEvent = { type: "trade"; trade: Trade };

export type LiveEvent =
  | PriceEvent
  | FeedEvent
  | WatchingEvent
  | OrderEvent
  | FillEvent
  | WalletEvent
  | PositionEvent
  | HoldingEvent
  | TradeEvent;

// ---- numbers ------------------------------------------------------------------------------

/** Columns that hold numbers (numeric, int, bigint), wherever they appear. */
const NUMERIC = new Set([
  "start_amount",
  "cash",
  "blocked_cash",
  "free_cash",
  "qty",
  "limit_price",
  "trigger_price",
  "seq",
  "price",
  "ltp",
  "ltp_at_fill",
  "avg_price",
  "buy_price",
  "sell_price",
  "buy_charges",
  "sell_charges",
  "gross",
  "net",
  "quiz_score",
  "ratio_num",
  "ratio_den",
  "bars",
  "reset_count",
  "open_orders",
  "needs",
  "o",
  "h",
  "l",
  "c",
]);
/** jsonb columns whose values are all numbers. */
const NUMERIC_MAPS = new Set(["charges"]);

/** A number from a number or a numeric string; null for null, undefined, "" or junk. */
export function toNum(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "") {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function numMap(v: unknown): unknown {
  if (typeof v === "number") return v;
  if (v === null || typeof v !== "object" || Array.isArray(v)) return toNum(v) ?? v;
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, toNum(x) ?? x]));
}

/** A row with its numeric columns as numbers. Other values are kept as they are. */
export function fromRow<T>(row: Record<string, unknown>): T {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(row)) {
    if (NUMERIC.has(k) && v !== null && v !== undefined) out[k] = toNum(v);
    else if (NUMERIC_MAPS.has(k) && v !== null && v !== undefined) out[k] = numMap(v);
    else out[k] = v;
  }
  return out as T;
}

/** A WS fill record (engine field names) as a Fill row: ltp → ltp_at_fill, at → filled_at. */
export function normalizeFill(e: Record<string, unknown>): Fill {
  const { ltp, at, ...rest } = e;
  return fromRow<Fill>({ ...rest, ltp_at_fill: ltp, filled_at: at });
}

function isObject(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

/** A parsed WS message as a LiveEvent, or null if it is not one (e.g. "ready"). */
export function normalizeEvent(m: unknown): LiveEvent | null {
  if (!isObject(m) || typeof m.type !== "string") return null;
  switch (m.type) {
    case "price":
    case "position":
    case "holding":
      return fromRow<LiveEvent>(m);
    case "feed":
    case "watching":
      return m as LiveEvent;
    case "order":
      return isObject(m.order) ? { type: "order", order: fromRow<Order>(m.order) } : null;
    case "fill": {
      if (!isObject(m.fill)) return null;
      const ev: FillEvent = { type: "fill", fill: normalizeFill(m.fill) };
      if (typeof m.note === "string") ev.note = m.note;
      return ev;
    }
    case "wallet":
      return isObject(m.wallet)
        ? { type: "wallet", wallet: fromRow<WalletEvent["wallet"]>(m.wallet) }
        : null;
    case "trade":
      return isObject(m.trade) ? { type: "trade", trade: fromRow<Trade>(m.trade) } : null;
    default:
      return null;
  }
}
