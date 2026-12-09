"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import { totalCharges } from "@/lib/book";
import { inr, istDateTime } from "@/lib/format";
import { RequireStep, useMe } from "@/lib/session";
import { supabase } from "@/lib/supabase";
import { fromRow, type Trade } from "@/lib/types";

function Trades() {
  const { me, reload } = useMe();
  const walletId = me?.wallet?.id;
  const [trades, setTrades] = useState<Trade[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  // /me is read at sign-in; re-read it so an admin reset since then shows the new wallet.
  useEffect(() => {
    void reload();
  }, [reload]);

  // Every trade of this user, earlier wallets included: a reset keeps the history.
  const userId = me?.profile.id;
  useEffect(() => {
    if (!userId) return;
    let off = false;
    supabase
      .from("trades")
      .select("*")
      .eq("user_id", userId)
      .order("closed_at", { ascending: false })
      .then(({ data, error: err }) => {
        if (off) return;
        if (err) setError(err.message);
        else setTrades((data ?? []).map((r) => fromRow<Trade>(r)));
      });
    return () => {
      off = true;
    };
  }, [userId]);

  // Totals are for the active wallet only.
  const current = trades?.filter((t) => t.wallet_id === walletId) ?? [];
  const net = current.reduce((s, t) => s + t.net, 0);
  const cell = { padding: "0.25rem 0.5rem", textAlign: "right" as const };
  return (
    <main>
      <h1 style={{ fontSize: "1.4rem" }}>Trades</h1>
      {error && <p role="alert">{error}</p>}
      {trades === null && !error && <p>Loading…</p>}
      {trades && trades.length === 0 && <p>No closed trades yet.</p>}
      {trades && trades.length > 0 && (
        <>
          <p>
            Total net <strong style={{ color: net >= 0 ? "#16a34a" : "#dc2626" }}>{inr(net)}</strong>
            {" · "}Total charges <strong>{inr(totalCharges(current))}</strong>
          </p>
          <div style={{ overflowX: "auto" }}>
            <table style={{ borderCollapse: "collapse", width: "100%" }}>
              <thead>
                <tr>
                  <th style={{ ...cell, textAlign: "left" }}>Symbol</th>
                  <th style={cell}>Product</th>
                  <th style={cell}>Qty</th>
                  <th style={cell}>Buy</th>
                  <th style={cell}>Sell</th>
                  <th style={cell}>Net</th>
                  <th style={cell}>Closed</th>
                </tr>
              </thead>
              <tbody>
                {trades.map((t) => (
                  <tr key={t.id}>
                    <td style={{ ...cell, textAlign: "left" }}>
                      <Link href={`/trades/${t.id}`}>{t.symbol}</Link>
                      {t.wallet_id !== walletId && (
                        <>
                          {" "}
                          <small>Earlier wallet</small>
                        </>
                      )}
                    </td>
                    <td style={cell}>{t.product}</td>
                    <td style={cell}>{t.qty}</td>
                    <td style={cell}>{inr(t.buy_price)}</td>
                    <td style={cell}>{inr(t.sell_price)}</td>
                    <td style={{ ...cell, color: t.net >= 0 ? "#16a34a" : "#dc2626" }}>{inr(t.net)}</td>
                    <td style={cell}>{istDateTime(t.closed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </main>
  );
}

export default function TradesPage() {
  return (
    <RequireStep>
      <AppShell>
        <Trades />
      </AppShell>
    </RequireStep>
  );
}
