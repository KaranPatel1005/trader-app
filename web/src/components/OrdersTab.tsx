"use client";

import { useState } from "react";
import { ApiError, cancelOrder } from "@/lib/api";
import { inr, istTime } from "@/lib/format";
import { usePlayground } from "@/lib/store";
import type { Order } from "@/lib/types";
import ModifyOrderDialog from "./ModifyOrderDialog";

const istDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
const MODIFIABLE = new Set(["LIMIT", "SL", "SL-M"]);

function prices(o: Order): string {
  const parts: string[] = [];
  if (o.limit_price !== null) parts.push(`Limit ${inr(o.limit_price)}`);
  if (o.trigger_price !== null) parts.push(`Trigger ${inr(o.trigger_price)}`);
  return parts.join(" · ");
}

export default function OrdersTab() {
  const { orders, fills } = usePlayground();
  const [modifying, setModifying] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const today = istDay.format(new Date());
  const open = orders.filter((o) => o.status === "OPEN");
  const others = orders.filter((o) => o.status !== "OPEN" && istDay.format(new Date(o.placed_at)) === today);
  const list = [...open, ...others];

  async function cancel(o: Order) {
    if (!window.confirm("Cancel this order?")) return;
    setError(null);
    try {
      await cancelOrder(o.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Could not cancel the order.");
    }
  }

  if (list.length === 0) return <p>No orders today.</p>;
  return (
    <section aria-label="Orders">
      {error && <p role="alert" style={{ color: "#c62828" }}>{error}</p>}
      <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
        {list.map((o) => {
          const notes = (fills[o.id] ?? []).filter((f) => f.fill.source === "catch_up" && f.note);
          const canEdit = o.status === "OPEN" && MODIFIABLE.has(o.type);
          return (
            <li key={o.id} style={{ borderBottom: "1px solid #ddd", padding: "0.5rem 0" }}>
              <div>
                <strong>{o.symbol}</strong> {o.side} {o.product} {o.type} · Qty {o.qty}
                {prices(o) && ` · ${prices(o)}`}
              </div>
              <div>
                {o.status} · {istTime(o.placed_at)}
                {o.square_off && " · Auto square-off 15:10"}
              </div>
              {o.status === "REJECTED" && o.reject_reason && <div>{o.reject_reason}</div>}
              {notes.map((n) => (
                <div key={n.fill.id}>{n.note}</div>
              ))}
              {canEdit && (
                <div style={{ marginTop: "0.3rem" }}>
                  <button type="button" onClick={() => setModifying(modifying === o.id ? null : o.id)}>Modify</button>{" "}
                  <button type="button" onClick={() => void cancel(o)}>Cancel</button>
                </div>
              )}
              {modifying === o.id && <ModifyOrderDialog order={o} onClose={() => setModifying(null)} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
