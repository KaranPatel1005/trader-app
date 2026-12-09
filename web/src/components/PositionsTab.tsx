"use client";

import { useEffect, useState } from "react";
import { supabase } from "@/lib/supabase";
import { usePlayground } from "@/lib/store";
import BookRow from "./BookRows";

const FALLBACK = "15:10";

function useSquareoff(): string {
  const [time, setTime] = useState(FALLBACK);
  useEffect(() => {
    let alive = true;
    void Promise.resolve(supabase.from("settings").select("value").eq("key", "mis_times").maybeSingle()).then(
      (r: { data: { value?: { squareoff?: unknown } } | null }) => {
        const v = r?.data?.value?.squareoff;
        if (alive && typeof v === "string" && v) setTime(v);
      },
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, []);
  return time;
}

export function showOrderForm(): void {
  const el = document.querySelector('[data-tour="order-form"]');
  if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "start" });
}

export default function PositionsTab() {
  const { positions, select, setDraft } = usePlayground();
  const squareoff = useSquareoff();
  return (
    <section aria-label="Positions">
      {positions.length === 0 ? (
        <p>No open positions.</p>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
          {positions.map((p) => (
            <BookRow
              key={p.symbol}
              row={p}
              action="Exit"
              onAction={() => {
                select(p.symbol);
                setDraft({ side: "SELL", product: "MIS", type: "MARKET", qty: p.qty });
                showOrderForm();
              }}
            />
          ))}
        </ul>
      )}
      <p>Intraday positions are squared off automatically at {squareoff} IST.</p>
    </section>
  );
}
