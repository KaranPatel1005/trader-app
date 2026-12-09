import { describe, expect, it } from "vitest";
import { applyBookEvent, todayPnl, totalCharges, tradeLeg, unrealised, upsertOrder } from "./book";
import type { Order, Position, Trade } from "./types";

function order(id: string, updated_at: string, placed_at: string, status: Order["status"] = "OPEN"): Order {
  return {
    id, client_order_id: id, user_id: "u", wallet_id: "w", symbol: "TCS", side: "BUY",
    product: "MIS", type: "MARKET", qty: 1, limit_price: null, trigger_price: null, status,
    reject_reason: null, triggered: false, blocked_cash: 0, square_off: false, seq: 1,
    placed_at, updated_at,
  };
}

function trade(closed_at: string, net: number, total = 1): Trade {
  return {
    id: closed_at, user_id: "u", wallet_id: "w", symbol: "TCS", product: "MIS", qty: 1,
    buy_price: 1, sell_price: 1, buy_charges: 0, sell_charges: 0, charges: { total },
    gross: net, net, sell_fill_id: "s", buy_fill_id: "b", opened_at: closed_at, closed_at,
  };
}

describe("upsertOrder", () => {
  it("replaces an order with a newer updated_at and ignores an older one", () => {
    const a = order("a", "2026-12-09T05:00:00Z", "2026-12-09T04:00:00Z");
    const newer = order("a", "2026-12-09T06:00:00Z", "2026-12-09T04:00:00Z", "FILLED");
    const older = order("a", "2026-12-09T04:30:00Z", "2026-12-09T04:00:00Z", "CANCELLED");
    expect(upsertOrder([a], newer)[0].status).toBe("FILLED");
    expect(upsertOrder([newer], older)[0].status).toBe("FILLED");
  });
  it("sorts by placed_at descending", () => {
    const a = order("a", "2026-12-09T05:00:00Z", "2026-12-09T04:00:00Z");
    const b = order("b", "2026-12-09T05:00:00Z", "2026-12-09T04:30:00Z");
    expect(upsertOrder([a], b).map((o) => o.id)).toEqual(["b", "a"]);
  });
});

describe("applyBookEvent", () => {
  const p: Position = { wallet_id: "w", symbol: "TCS", qty: 5, avg_price: 100 };
  it("updates and adds rows", () => {
    expect(applyBookEvent([p], { wallet_id: "w", symbol: "TCS", qty: 7, avg_price: 101 })[0].qty).toBe(7);
    expect(applyBookEvent([p], { wallet_id: "w", symbol: "INFY", qty: 1, avg_price: 9 })).toHaveLength(2);
  });
  it("removes the row when qty is 0", () => {
    expect(applyBookEvent([p], { wallet_id: "w", symbol: "TCS", qty: 0, avg_price: 0 })).toEqual([]);
  });
});

describe("unrealised", () => {
  it("is (ltp - avg) * qty, null without an LTP", () => {
    expect(unrealised({ qty: 10, avg_price: 100 }, 103.5)).toBe(35);
    expect(unrealised({ qty: 10, avg_price: 100 }, null)).toBeNull();
  });
});

describe("todayPnl", () => {
  const now = new Date("2026-12-09T05:00:00Z");
  it("counts trades closed today in IST only", () => {
    const trades = [trade("2026-12-09T09:00:00Z", 100), trade("2026-12-08T18:00:00Z", 50)];
    expect(todayPnl(trades, [], {}, now)).toBe(100);
  });
  it("adds MIS unrealised from positions", () => {
    const positions: Position[] = [{ wallet_id: "w", symbol: "TCS", qty: 10, avg_price: 100 }];
    expect(todayPnl([trade("2026-12-09T09:00:00Z", 100)], positions, { TCS: 103.5 }, now)).toBe(135);
    expect(todayPnl([], positions, {}, now)).toBe(0);
  });
});

describe("totalCharges", () => {
  it("sums charges.total, falling back to buy + sell charges", () => {
    const t = trade("2026-12-09T09:00:00Z", 1, 3);
    const u = { ...trade("2026-12-09T09:00:00Z", 1), charges: undefined, buy_charges: 1, sell_charges: 2 };
    expect(totalCharges([t, u])).toBe(6);
  });
});

describe("tradeLeg", () => {
  it("scales a fill's charges to this trade's share (a 4-of-10 partial sell)", () => {
    const fill = { brokerage: 20, stt: 10, gst: 3.6, total: 33.6 };
    expect(tradeLeg(fill, 13.44)).toEqual({ brokerage: 8, stt: 4, gst: 1.44, total: 13.44 });
  });

  it("the total row is always the trade's own figure", () => {
    const leg = tradeLeg({ brokerage: 0.01, stt: 0.01, total: 0.02 }, 0.01);
    expect(leg.total).toBe(0.01);
  });

  it("with no fill charges, only the trade's total", () => {
    expect(tradeLeg(undefined, 12)).toEqual({ total: 12 });
    expect(tradeLeg({ total: 0 }, 0)).toEqual({ total: 0 });
  });
});
