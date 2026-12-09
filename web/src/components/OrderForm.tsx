"use client";

import { useEffect, useRef, useState } from "react";
import { ApiError, placeOrder, previewOrder } from "@/lib/api";
import { inr } from "@/lib/format";
import {
  newClientOrderId,
  toRequest,
  usesLimit,
  usesTrigger,
  validate,
  type FormState,
} from "@/lib/orderForm";
import { usePlayground } from "@/lib/store";
import type { Preview } from "@/lib/types";

const INITIAL: FormState = { side: "BUY", product: "MIS", type: "MARKET", qty: "1", limit: "", trigger: "" };
const PREVIEW_MS = 300;

type Outcome = { kind: "ok" | "error"; text: string };

export default function OrderForm({ symbol }: { symbol: string }) {
  const { draft, setDraft } = usePlayground();
  const [form, setForm] = useState<FormState>(INITIAL);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [preview, setPreview] = useState<{ key: string; value: Preview } | null>(null);
  const idRef = useRef<string | null>(null);
  const inFlight = useRef(false);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // Exit/Sell buttons elsewhere hand over a draft: take it once, then clear it.
  useEffect(() => {
    if (!draft) return;
    idRef.current = null;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- applying an external draft
    setForm((f) => ({
      side: draft.side ?? f.side,
      product: draft.product ?? f.product,
      type: draft.type ?? f.type,
      qty: draft.qty !== undefined ? String(draft.qty) : f.qty,
      limit: draft.limit !== undefined ? String(draft.limit) : f.limit,
      trigger: draft.trigger !== undefined ? String(draft.trigger) : f.trigger,
    }));
    setOutcome(null);
    setDraft(null);
  }, [draft, setDraft]);

  const problem = validate(form);
  // The preview body: the order without its id. The key changes whenever the order does.
  const key = problem === null ? JSON.stringify({ ...toRequest(form, symbol, ""), client_order_id: undefined }) : null;

  useEffect(() => {
    if (key === null) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      const { client_order_id: _id, ...req } = toRequest(form, symbol, "");
      void _id;
      previewOrder(req).then(
        (value) => {
          if (!cancelled) setPreview({ key, value });
        },
        () => {
          if (!cancelled) setPreview(null);
        },
      );
    }, PREVIEW_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // `key` captures every field of `form` and the symbol that the request is made from.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  function edit(patch: Partial<FormState>) {
    idRef.current = null; // a changed order is a new order
    setOutcome(null);
    setForm((f) => ({ ...f, ...patch }));
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (inFlight.current || validate(form) !== null) return;
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    idRef.current ??= newClientOrderId();
    try {
      const o = await placeOrder(toRequest(form, symbol, idRef.current));
      idRef.current = null;
      if (aliveRef.current) {
        setOutcome(
          o.status === "REJECTED"
            ? { kind: "error", text: `Rejected: ${o.reject_reason ?? ""}` }
            : { kind: "ok", text: "Order placed" },
        );
      }
    } catch (err) {
      // Keep the id: pressing again retries the same order.
      if (aliveRef.current) {
        setOutcome({ kind: "error", text: err instanceof ApiError ? err.detail : "Could not place the order." });
      }
    } finally {
      inFlight.current = false;
      if (aliveRef.current) setBusy(false);
    }
  }

  const shown = preview && preview.key === key ? preview.value : null;
  const field = { display: "block", marginBottom: "0.6rem" } as const;
  const input = { display: "block", width: "100%", padding: "0.5rem", fontSize: "1rem", boxSizing: "border-box" } as const;

  return (
    <form onSubmit={(e) => void submit(e)} data-tour="order-form" aria-label={`Order ${symbol}`}>
      <div role="group" aria-label="Side" style={{ display: "flex", gap: "0.5rem", marginBottom: "0.6rem" }}>
        {(["BUY", "SELL"] as const).map((s) => (
          <button
            key={s}
            type="button"
            aria-pressed={form.side === s}
            onClick={() => edit({ side: s })}
            style={{ flex: 1, padding: "0.6rem", fontWeight: form.side === s ? 700 : 400 }}
          >
            {s}
          </button>
        ))}
      </div>
      <label style={field}>
        Qty
        <input
          inputMode="numeric"
          value={form.qty}
          onChange={(e) => edit({ qty: e.target.value })}
          style={input}
        />
      </label>
      <label style={field} data-tour="order-type">
        Type
        <select value={form.type} onChange={(e) => edit({ type: e.target.value as FormState["type"] })} style={input}>
          <option value="MARKET">Market</option>
          <option value="LIMIT">Limit</option>
          <option value="SL">Stop-loss limit</option>
          <option value="SL-M">Stop-loss market</option>
        </select>
      </label>
      {usesLimit(form.type) && (
        <label style={field}>
          Limit price
          <input
            inputMode="decimal"
            value={form.limit}
            onChange={(e) => edit({ limit: e.target.value })}
            style={input}
          />
        </label>
      )}
      {usesTrigger(form.type) && (
        <label style={field}>
          Trigger price
          <input
            inputMode="decimal"
            value={form.trigger}
            onChange={(e) => edit({ trigger: e.target.value })}
            style={input}
          />
        </label>
      )}
      <label style={field}>
        Product
        <select value={form.product} onChange={(e) => edit({ product: e.target.value as FormState["product"] })} style={input}>
          <option value="MIS">Intraday</option>
          <option value="CNC">Delivery</option>
        </select>
      </label>
      {problem && <p style={{ color: "#8a1c1c", margin: "0 0 0.6rem" }}>{problem}</p>}
      {shown && (
        <>
          <p style={{ margin: "0 0 0.3rem" }}>{`Est. charges ${inr(shown.charges)} · Needs ${inr(shown.needs)}`}</p>
          {!shown.ok && shown.reason && <p style={{ color: "#8a1c1c", margin: "0 0 0.6rem" }}>{shown.reason}</p>}
        </>
      )}
      <button type="submit" disabled={busy || problem !== null} style={{ padding: "0.7rem 1rem", fontSize: "1rem", width: "100%" }}>
        Place practice order
      </button>
      {outcome && (
        <p role={outcome.kind === "error" ? "alert" : "status"} style={{ margin: "0.6rem 0 0" }}>
          {outcome.text}
        </p>
      )}
    </form>
  );
}
