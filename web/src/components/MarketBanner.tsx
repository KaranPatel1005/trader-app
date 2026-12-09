"use client";

import Link from "next/link";
import { useSyncExternalStore } from "react";
import { connection, OFFLINE_COPY } from "@/lib/api";
import { istDateTime } from "@/lib/format";
import type { LiveState } from "@/lib/live";
import type { MarketState } from "@/lib/store";

const bar = { padding: "0.5rem 0.75rem", borderRadius: 6, margin: "0 0 0.75rem", background: "#fff4d6" } as const;

export default function MarketBanner({
  market,
  liveState,
}: {
  market: MarketState | null;
  liveState: LiveState;
}) {
  const apiOffline = useSyncExternalStore(
    connection.subscribe,
    () => connection.offline,
    () => false,
  );
  if (liveState === "offline" || apiOffline) {
    return (
      <p role="status" style={bar}>
        {OFFLINE_COPY}
      </p>
    );
  }
  if (!market) return null; // nothing is known until the first market answer
  if (!market.open) {
    return (
      <p role="status" style={bar}>
        <span>
          Market closed{market.next_open ? ` · opens ${istDateTime(market.next_open)}` : ""}
        </span>{" "}
        <Link href="/">Read a lesson meanwhile</Link>
      </p>
    );
  }
  if (market.delayed) {
    return (
      <p role="status" style={bar}>
        Prices delayed
      </p>
    );
  }
  return null;
}
