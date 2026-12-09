"use client";

import { usePlayground } from "@/lib/store";
import BookRow from "./BookRows";
import { showOrderForm } from "./PositionsTab";

export default function HoldingsTab() {
  const { holdings, select, setDraft } = usePlayground();
  return (
    <section aria-label="Holdings">
      {holdings.length === 0 ? (
        <p>No holdings.</p>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
          {holdings.map((h) => (
            <BookRow
              key={h.symbol}
              row={h}
              action="Sell"
              onAction={() => {
                select(h.symbol);
                setDraft({ side: "SELL", product: "CNC", type: "LIMIT", qty: h.qty });
                showOrderForm();
              }}
            />
          ))}
        </ul>
      )}
      <p>Dividends are not added in practice.</p>
    </section>
  );
}
