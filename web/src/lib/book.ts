import type { Order, Position, Trade } from "./types";

// Pure helpers for the playground: merging rows with live events and the P&L figures.

const round2 = (n: number): number => {
  const r = Math.round(n * 100) / 100;
  return r === 0 ? 0 : r; // no -0
};

/** Add or replace an order, keeping the newest updated_at per id; newest placed first. */
export function upsertOrder(list: Order[], o: Order): Order[] {
  const existing = list.find((x) => x.id === o.id);
  let next: Order[];
  if (!existing) next = [...list, o];
  else if (Date.parse(o.updated_at) >= Date.parse(existing.updated_at))
    next = list.map((x) => (x.id === o.id ? o : x));
  else next = list;
  return [...next].sort((a, b) => Date.parse(b.placed_at) - Date.parse(a.placed_at));
}

/** Apply a position/holding event: qty 0 removes the row. Used for holdings too. */
export function applyBookEvent(
  list: Position[],
  e: { wallet_id: string; symbol: string; qty: number; avg_price: number },
): Position[] {
  const rest = list.filter((p) => !(p.wallet_id === e.wallet_id && p.symbol === e.symbol));
  if (e.qty === 0) return rest;
  const row: Position = { wallet_id: e.wallet_id, symbol: e.symbol, qty: e.qty, avg_price: e.avg_price };
  const i = list.findIndex((p) => p.wallet_id === e.wallet_id && p.symbol === e.symbol);
  if (i === -1) return [...rest, row];
  const out = [...list];
  out[i] = { ...list[i], ...row };
  return out;
}

/** (ltp - avg_price) * qty rounded to 2, or null without an LTP. */
export function unrealised(p: { qty: number; avg_price: number }, ltp: number | null): number | null {
  if (ltp === null || ltp === undefined) return null;
  return round2((ltp - p.avg_price) * p.qty);
}

const istDay = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Kolkata",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/**
 * The header's "Today": net of trades closed on today's IST date plus the unrealised P&L of
 * open MIS positions. Holdings (CNC) are not included.
 */
export function todayPnl(
  trades: Trade[],
  positions: Position[],
  prices: Record<string, number>,
  now: Date,
): number {
  const today = istDay.format(now);
  let sum = 0;
  for (const t of trades) {
    if (istDay.format(new Date(t.closed_at)) === today) sum += t.net;
  }
  for (const p of positions) sum += unrealised(p, prices[p.symbol] ?? null) ?? 0;
  return round2(sum);
}

/** Total charges paid across trades. */
export function totalCharges(trades: Trade[]): number {
  let sum = 0;
  for (const t of trades) sum += t.charges?.total ?? t.buy_charges + t.sell_charges;
  return round2(sum);
}

/**
 * One leg of a trade's charges table. A fill can be shared by several trades (a partial
 * sell, or one SELL closing two lots), and the engine gives each trade only its slice, so
 * each key of the fill's charges is scaled by tradeAmount / fill total. The total is the
 * trade's own figure; per-key rows may differ from it by a paisa of rounding.
 */
export function tradeLeg(
  fillCharges: Record<string, number> | undefined,
  tradeAmount: number,
): Record<string, number> {
  const total = fillCharges?.total;
  if (!fillCharges || !total) return { total: tradeAmount };
  const share = tradeAmount / total;
  const leg: Record<string, number> = {};
  for (const [k, v] of Object.entries(fillCharges)) {
    if (k !== "total") leg[k] = round2(v * share);
  }
  leg.total = tradeAmount;
  return leg;
}
