"use client";

import { inr } from "@/lib/format";
import { usePlayground } from "@/lib/store";
import OrderForm from "./OrderForm";
import PriceChart from "./PriceChart";

export default function StockPanel() {
  const { selected, prices } = usePlayground();
  if (!selected) return <p>Pick a symbol from the watchlist.</p>;
  const price = prices[selected];
  return (
    <section aria-label={`${selected} panel`} data-tour="stock">
      <h2 style={{ fontSize: "1.1rem", margin: "0.5rem 0" }}>
        {selected}{" "}
        <span style={{ color: price?.stale ? "#999" : "inherit" }} title={price?.stale ? "Price not live right now" : undefined}>
          {price ? inr(price.ltp) : "-"}
        </span>
      </h2>
      {/* Sibling keys must differ: both remount when the symbol changes. */}
      <PriceChart key={`chart-${selected}`} symbol={selected} />
      <OrderForm key={`form-${selected}`} symbol={selected} />
    </section>
  );
}
