"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import ChargesTable from "@/components/ChargesTable";
import DayChart, { type DayMarker } from "@/components/DayChart";
import { tradeLeg } from "@/lib/book";
import { inr, istDateTime } from "@/lib/format";
import { RequireStep } from "@/lib/session";
import { supabase } from "@/lib/supabase";
import { fromRow, type Fill, type Order, type Trade } from "@/lib/types";
import { whyFilled } from "@/lib/whyFilled";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const istDay = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Kolkata",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

type Loaded = {
  trade: Trade;
  buyFill: Fill | null;
  sellFill: Fill | null;
  buyOrder: Order | null;
  sellOrder: Order | null;
};

async function load(id: string): Promise<Loaded | null> {
  const t = await supabase.from("trades").select("*").eq("id", id).maybeSingle();
  if (t.error) throw new Error(t.error.message);
  if (!t.data) return null;
  const trade = fromRow<Trade>(t.data);
  const fillIds = [trade.sell_fill_id, ...(UUID.test(trade.buy_fill_id) ? [trade.buy_fill_id] : [])];
  const f = await supabase.from("fills").select("*").in("id", fillIds);
  if (f.error) throw new Error(f.error.message);
  const fills = (f.data ?? []).map((r) => fromRow<Fill>(r));
  const sellFill = fills.find((x) => x.id === trade.sell_fill_id) ?? null;
  const buyFill = fills.find((x) => x.id === trade.buy_fill_id) ?? null;
  const orderIds = [sellFill?.order_id, buyFill?.order_id].filter((x): x is string => !!x);
  let orders: Order[] = [];
  if (orderIds.length) {
    const o = await supabase.from("orders").select("*").in("id", orderIds);
    if (o.error) throw new Error(o.error.message);
    orders = (o.data ?? []).map((r) => fromRow<Order>(r));
  }
  return {
    trade,
    buyFill,
    sellFill,
    buyOrder: orders.find((x) => x.id === buyFill?.order_id) ?? null,
    sellOrder: orders.find((x) => x.id === sellFill?.order_id) ?? null,
  };
}

function TradeDetail() {
  const { id } = useParams<{ id: string }>();
  const [data, setData] = useState<Loaded | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let off = false;
    load(id).then(
      (d) => !off && setData(d),
      (e: unknown) => !off && setError(e instanceof Error ? e.message : "Could not load the trade."),
    );
    return () => {
      off = true;
    };
  }, [id]);

  if (error) return <main><p role="alert">{error}</p></main>;
  if (data === undefined) return <main><p>Loading…</p></main>;
  if (data === null)
    return (
      <main>
        <p>Trade not found.</p>
        <Link href="/trades">Back to trades</Link>
      </main>
    );

  const { trade, buyFill, sellFill, buyOrder, sellOrder } = data;
  const markers: DayMarker[] = [];
  if (buyFill) markers.push({ kind: "entry", at: buyFill.filled_at, price: buyFill.price });
  if (sellFill) markers.push({ kind: "exit", at: sellFill.filled_at, price: sellFill.price });
  const day = istDay.format(new Date(trade.closed_at));
  // This trade's share of each fill's charges, so the table agrees with the trade's net.
  const buyCharges = tradeLeg(buyFill?.charges, trade.buy_charges);
  const sellCharges = tradeLeg(sellFill?.charges, trade.sell_charges);

  return (
    <main>
      <p><Link href="/trades">← Trades</Link></p>
      <h1 style={{ fontSize: "1.4rem" }}>
        {trade.symbol} · {trade.product} · {trade.qty} shares
      </h1>
      <p>
        Bought at {inr(trade.buy_price)}, sold at {inr(trade.sell_price)}. Net{" "}
        <strong style={{ color: trade.net >= 0 ? "#16a34a" : "#dc2626" }}>{inr(trade.net)}</strong>{" "}
        (gross {inr(trade.gross)}). Closed {istDateTime(trade.closed_at)}.
      </p>
      <DayChart symbol={trade.symbol} day={day} markers={markers} />
      <ChargesTable buy={buyCharges} sell={sellCharges} />
      <h2 style={{ fontSize: "1.1rem" }}>Why it filled here</h2>
      {buyOrder && buyFill ? (
        <p><strong>Buy:</strong> {whyFilled(buyOrder, buyFill)}</p>
      ) : (
        <p><strong>Buy:</strong> This position was carried in, so its opening order is not shown.</p>
      )}
      {sellOrder && sellFill && <p><strong>Sell:</strong> {whyFilled(sellOrder, sellFill)}</p>}
    </main>
  );
}

export default function TradePage() {
  return (
    <RequireStep>
      <AppShell>
        <TradeDetail />
      </AppShell>
    </RequireStep>
  );
}
