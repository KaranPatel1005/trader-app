"use client";

import { todayPnl } from "@/lib/book";
import { inr } from "@/lib/format";
import { usePlayground } from "@/lib/store";

export const GAIN = "#0a7d33";
export const LOSS = "#c62828";

/** "+₹1,240.50" / "-₹1,240.50" (zero shows "+"). */
export function signedInr(n: number): string {
  return `${n < 0 ? "-" : "+"}${inr(Math.abs(n))}`;
}

export default function WalletHeader() {
  const { wallet, trades, positions, prices } = usePlayground();
  if (!wallet) return null;
  const ltps: Record<string, number> = {};
  for (const [s, p] of Object.entries(prices)) ltps[s] = p.ltp;
  const today = todayPnl(trades, positions, ltps, new Date());
  const free = wallet.free_cash ?? wallet.cash - wallet.blocked_cash;
  return (
    <div
      data-tour="wallet-header"
      style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem 1.2rem", margin: "0 0 0.75rem" }}
    >
      <span>Wallet {inr(wallet.start_amount ?? wallet.cash)}</span>
      <span>Free {inr(free)}</span>
      <span>
        Today{" "}
        <strong data-testid="today-pnl" style={{ color: today < 0 ? LOSS : GAIN }}>
          {signedInr(today)}
        </strong>
      </span>
    </div>
  );
}
