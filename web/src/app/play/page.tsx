"use client";

import AppShell from "@/components/AppShell";
import MarketBanner from "@/components/MarketBanner";
import StockPanel from "@/components/StockPanel";
import Watchlist from "@/components/Watchlist";
import { RequireStep } from "@/lib/session";
import { PlaygroundProvider, usePlayground } from "@/lib/store";

function Play() {
  const { market, liveState } = usePlayground();
  return (
    <main>
      <h1 style={{ fontSize: "1.4rem", margin: "0 0 0.5rem" }}>Play</h1>
      <MarketBanner market={market} liveState={liveState} />
      <div style={{ display: "flex", flexWrap: "wrap", gap: "1rem", alignItems: "flex-start" }}>
        <div style={{ flex: "1 1 280px", minWidth: 0 }}>
          <Watchlist />
        </div>
        <div style={{ flex: "2 1 340px", minWidth: 0 }}>
          <StockPanel />
        </div>
      </div>
    </main>
  );
}

export default function PlayPage() {
  return (
    <RequireStep>
      <PlaygroundProvider>
        <AppShell>
          <Play />
        </AppShell>
      </PlaygroundProvider>
    </RequireStep>
  );
}
