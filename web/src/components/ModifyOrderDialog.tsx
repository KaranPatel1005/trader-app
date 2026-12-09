"use client";

import { useState } from "react";
import { ApiError, modifyOrder } from "@/lib/api";
import { usesLimit, usesTrigger, validate, type FormState } from "@/lib/orderForm";
import type { Order, OrderPatch } from "@/lib/types";

export default function ModifyOrderDialog({ order, onClose }: { order: Order; onClose: () => void }) {
  const [qty, setQty] = useState(String(order.qty));
  const [limit, setLimit] = useState(order.limit_price === null ? "" : String(order.limit_price));
  const [trigger, setTrigger] = useState(order.trigger_price === null ? "" : String(order.trigger_price));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const form: FormState = { side: order.side, product: order.product, type: order.type, qty, limit, trigger };
    const problem = validate(form);
    if (problem) {
      setError(problem);
      return;
    }
    const patch: OrderPatch = { qty: Number(qty) };
    if (usesLimit(order.type)) patch.limit_price = Number(limit);
    if (usesTrigger(order.type)) patch.trigger_price = Number(trigger);
    setBusy(true);
    setError(null);
    try {
      await modifyOrder(order.id, patch);
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Could not modify the order.");
      setBusy(false);
    }
  }

  const input = { display: "block", width: "100%", padding: "0.5rem", fontSize: "1rem", boxSizing: "border-box" } as const;
  return (
    <div role="dialog" aria-label={`Modify ${order.symbol} order`} style={{ border: "1px solid #999", padding: "0.75rem", margin: "0.5rem 0", background: "#fff" }}>
      <form onSubmit={(e) => void save(e)}>
        <label style={{ display: "block", marginBottom: "0.6rem" }}>
          Quantity
          <input style={input} inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value)} />
        </label>
        {usesLimit(order.type) && (
          <label style={{ display: "block", marginBottom: "0.6rem" }}>
            Limit price
            <input style={input} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} />
          </label>
        )}
        {usesTrigger(order.type) && (
          <label style={{ display: "block", marginBottom: "0.6rem" }}>
            Trigger price
            <input style={input} inputMode="decimal" value={trigger} onChange={(e) => setTrigger(e.target.value)} />
          </label>
        )}
        {error && <p role="alert" style={{ color: "#c62828" }}>{error}</p>}
        <button type="submit" disabled={busy}>Save</button>{" "}
        <button type="button" onClick={onClose}>Close</button>
      </form>
    </div>
  );
}
