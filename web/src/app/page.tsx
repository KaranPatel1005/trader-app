"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import { market as fetchMarket } from "@/lib/api";
import { inr, istDateTime } from "@/lib/format";
import { RequireStep, useMe } from "@/lib/session";
import type { MarketSnapshot } from "@/lib/types";

function Home() {
  const { me, reload } = useMe();
  const [market, setMarket] = useState<MarketSnapshot | null>(null);

  // /me is read at sign-in; re-read it so the free cash reflects trades since then.
  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    let alive = true;
    fetchMarket()
      .then((m) => {
        if (alive) setMarket(m);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  if (!me) return null;
  const w = me.wallet;
  return (
    <main style={{ maxWidth: 560, margin: "0 auto" }}>
      <h1>Hello, {me.profile.name || me.profile.email || "trader"}</h1>
      {market && !market.open && (
        <p role="status">
          Market closed{market.next_open ? ` · opens ${istDateTime(market.next_open)}` : ""}
        </p>
      )}
      {w && (
        <p>
          Practice wallet: started with {inr(w.start_amount ?? w.cash)}, free {inr(w.free_cash ?? w.cash - w.blocked_cash)}
        </p>
      )}
      <p>
        <Link href="/play" style={{ display: "inline-block", padding: "0.75rem 1rem", border: "1px solid #888", borderRadius: 6 }}>
          Open the playground
        </Link>
      </p>
      <section>
        <h2>Lessons</h2>
        <p>Lessons are on the way.</p>
      </section>
    </main>
  );
}

export default function HomePage() {
  return (
    <RequireStep>
      <AppShell>
        <Home />
      </AppShell>
    </RequireStep>
  );
}
