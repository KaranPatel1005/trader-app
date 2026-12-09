import { inr } from "./format";
import type { Fill, Order } from "./types";

/** Spec §6: shown with every catch-up fill (the backend's NOTE; fills rows do not store it). */
export const CATCH_UP_NOTE = "Filled while the practice exchange was offline, using minute prices.";
const CATCH_UP = `${CATCH_UP_NOTE} `;

/** Plain-words reason a fill got its price. Pure; amounts use inr. */
export function whyFilled(order: Order, fill: Fill): string {
  const prefix = fill.source === "catch_up" ? CATCH_UP : "";
  const price = inr(fill.price);
  const ltp = inr(fill.ltp_at_fill);
  const buy = order.side === "BUY";
  if (order.square_off) {
    return `${prefix}Intraday auto square-off at 15:10 at the live price minus slippage → ${price}.`;
  }
  switch (order.type) {
    case "MARKET":
      return `${prefix}Market ${buy ? "buy" : "sell"}: filled at the next live price ${ltp} ${
        buy ? "plus" : "minus"
      } 0.05% slippage, rounded to the ₹0.05 tick → ${price}.`;
    case "LIMIT":
      return `${prefix}Limit ${buy ? "buy" : "sell"} at ${inr(order.limit_price ?? fill.price)}: filled when the price reached ${ltp}, at the better of your limit and that price → ${price}.`;
    case "SL-M":
      return `${prefix}Stop-market: the price crossed your trigger ${inr(order.trigger_price ?? fill.price)}, so it filled like a market order at ${price}.`;
    case "SL":
      return `${prefix}Stop-limit: the price crossed your trigger ${inr(order.trigger_price ?? fill.price)}, then it filled as a limit order at ${price}.`;
  }
}
