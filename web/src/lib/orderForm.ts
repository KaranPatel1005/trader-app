import type { OrderRequest, OrderType, Product, Side } from "./types";

export type FormState = {
  side: Side;
  product: Product;
  type: OrderType;
  qty: string;
  limit: string;
  trigger: string;
};

export const usesLimit = (t: OrderType): boolean => t === "LIMIT" || t === "SL";
export const usesTrigger = (t: OrderType): boolean => t === "SL" || t === "SL-M";

function tickOk(p: number): boolean {
  return Math.abs(p * 100 - Math.round(p * 100)) <= 1e-6 && Math.round(p * 100) % 5 === 0;
}

/** The first problem with the form, or null when it can be sent. */
export function validate(f: FormState): string | null {
  const qty = Number(f.qty);
  if (f.qty.trim() === "" || !Number.isInteger(qty) || qty < 1) {
    return "Quantity must be a whole number of at least 1";
  }
  const limit = Number(f.limit);
  const trigger = Number(f.trigger);
  if (usesLimit(f.type) && (f.limit.trim() === "" || !Number.isFinite(limit))) {
    return "Enter a limit price";
  }
  if (usesTrigger(f.type) && (f.trigger.trim() === "" || !Number.isFinite(trigger))) {
    return "Enter a trigger price";
  }
  const prices = [
    ...(usesLimit(f.type) ? [limit] : []),
    ...(usesTrigger(f.type) ? [trigger] : []),
  ];
  if (prices.some((p) => !tickOk(p))) return "Price must be a multiple of ₹0.05";
  if (prices.some((p) => p <= 0)) return "Price must be greater than 0";
  return null;
}

/** The request body; only the prices this order type uses. Call after validate() passes. */
export function toRequest(f: FormState, symbol: string, clientOrderId: string): OrderRequest {
  const req: OrderRequest = {
    client_order_id: clientOrderId,
    symbol,
    side: f.side,
    product: f.product,
    type: f.type,
    qty: Number(f.qty),
  };
  if (usesLimit(f.type)) req.limit_price = Number(f.limit);
  if (usesTrigger(f.type)) req.trigger_price = Number(f.trigger);
  return req;
}

/** A UUID with its dashes: matches the backend's ^[A-Za-z0-9_-]+$. */
export function newClientOrderId(): string {
  return crypto.randomUUID();
}
