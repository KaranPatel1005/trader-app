import { describe, expect, it } from "vitest";
import { whyFilled } from "./whyFilled";
import type { Fill, Order } from "./types";

const order = (over: Partial<Order>): Order =>
  ({
    id: "o1", symbol: "TCS", side: "BUY", product: "MIS", type: "MARKET", qty: 1,
    limit_price: null, trigger_price: null, square_off: false, ...over,
  }) as Order;
const fill = (over: Partial<Fill>): Fill =>
  ({ id: "f1", price: 100.05, ltp_at_fill: 100, source: "live", ...over }) as Fill;

describe("whyFilled", () => {
  it("market buy", () => {
    expect(whyFilled(order({}), fill({}))).toBe(
      "Market buy: filled at the next live price ₹100.00 plus 0.05% slippage, rounded to the ₹0.05 tick → ₹100.05.",
    );
  });
  it("market sell", () => {
    expect(whyFilled(order({ side: "SELL" }), fill({ side: "SELL", price: 99.95 }))).toBe(
      "Market sell: filled at the next live price ₹100.00 minus 0.05% slippage, rounded to the ₹0.05 tick → ₹99.95.",
    );
  });
  it("limit buy", () => {
    expect(whyFilled(order({ type: "LIMIT", limit_price: 101 }), fill({ price: 100 }))).toBe(
      "Limit buy at ₹101.00: filled when the price reached ₹100.00, at the better of your limit and that price → ₹100.00.",
    );
  });
  it("limit sell", () => {
    expect(
      whyFilled(order({ type: "LIMIT", side: "SELL", limit_price: 99 }), fill({ side: "SELL", price: 100 })),
    ).toBe(
      "Limit sell at ₹99.00: filled when the price reached ₹100.00, at the better of your limit and that price → ₹100.00.",
    );
  });
  it("SL-M", () => {
    expect(whyFilled(order({ type: "SL-M", trigger_price: 98 }), fill({ price: 97.95 }))).toBe(
      "Stop-market: the price crossed your trigger ₹98.00, so it filled like a market order at ₹97.95.",
    );
  });
  it("SL", () => {
    expect(whyFilled(order({ type: "SL", trigger_price: 98, limit_price: 97 }), fill({ price: 97.5 }))).toBe(
      "Stop-limit: the price crossed your trigger ₹98.00, then it filled as a limit order at ₹97.50.",
    );
  });
  it("square-off uses its own template whatever the type", () => {
    expect(whyFilled(order({ square_off: true, side: "SELL" }), fill({ side: "SELL", price: 99.95 }))).toBe(
      "Intraday auto square-off at 15:10 at the live price minus slippage → ₹99.95.",
    );
  });
  it("catch-up prefix goes before the type template", () => {
    expect(
      whyFilled(order({ type: "LIMIT", limit_price: 101 }), fill({ price: 100, source: "catch_up" })),
    ).toBe(
      "Filled while the practice exchange was offline, using minute prices. Limit buy at ₹101.00: filled when the price reached ₹100.00, at the better of your limit and that price → ₹100.00.",
    );
  });
});
