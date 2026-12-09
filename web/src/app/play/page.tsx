"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import "driver.js/dist/driver.css";
import AppShell from "@/components/AppShell";
import MarketBanner from "@/components/MarketBanner";
import HoldingsTab from "@/components/HoldingsTab";
import OrdersTab from "@/components/OrdersTab";
import PositionsTab from "@/components/PositionsTab";
import StockPanel from "@/components/StockPanel";
import WalletHeader from "@/components/WalletHeader";
import Watchlist from "@/components/Watchlist";
import { maybeStartTour, startTour } from "@/lib/tour";
import { RequireStep } from "@/lib/session";
import { PlaygroundProvider, usePlayground } from "@/lib/store";

const TABS = ["Watchlist", "Positions", "Orders", "Holdings"] as const;
type Tab = (typeof TABS)[number];

function Play() {
  const { market, liveState, wallet } = usePlayground();
  const [tab, setTab] = useState<Tab>("Watchlist");
  const router = useRouter();
  const ready = wallet !== null;
  useEffect(() => {
    if (!ready) return;
    // Wait a beat so the watchlist and stock panel are in the DOM.
    const id = window.setTimeout(() => {
      const wantsTour = new URLSearchParams(window.location.search).get("tour") === "1";
      if (wantsTour) {
        startTour();
        router.replace("/play");
      } else {
        maybeStartTour();
      }
    }, 300);
    return () => window.clearTimeout(id);
  }, [ready, router]);
  return (
    <main>
      <h1 style={{ fontSize: "1.4rem", margin: "0 0 0.5rem" }}>Play</h1>
      <MarketBanner market={market} liveState={liveState} />
      <WalletHeader />
      <div style={{ display: "flex", flexWrap: "wrap", gap: "1rem", alignItems: "flex-start" }}>
        <div style={{ flex: "1 1 280px", minWidth: 0 }}>
          <div role="tablist" style={{ display: "flex", gap: "0.4rem", marginBottom: "0.5rem", flexWrap: "wrap" }}>
            {TABS.map((t) => (
              <button
                key={t}
                role="tab"
                type="button"
                aria-selected={tab === t}
                data-tour={t === "Positions" ? "positions-tab" : undefined}
                onClick={() => setTab(t)}
                style={{ fontWeight: tab === t ? 700 : 400 }}
              >
                {t}
              </button>
            ))}
          </div>
          {tab === "Watchlist" && <Watchlist />}
          {tab === "Positions" && <PositionsTab />}
          {tab === "Orders" && <OrdersTab />}
          {tab === "Holdings" && <HoldingsTab />}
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
