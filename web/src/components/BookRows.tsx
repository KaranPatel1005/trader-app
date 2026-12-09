"use client";

import { unrealised } from "@/lib/book";
import { inr } from "@/lib/format";
import { usePlayground } from "@/lib/store";
import type { Position } from "@/lib/types";
import { GAIN, LOSS, signedInr } from "./WalletHeader";

/** One position/holding row: qty, average, LTP, unrealised P&L and an action button. */
export default function BookRow({ row, action, onAction }: { row: Position; action: string; onAction: () => void }) {
  const { prices } = usePlayground();
  const ltp = prices[row.symbol]?.ltp ?? null;
  const pnl = unrealised(row, ltp);
  return (
    <li style={{ borderBottom: "1px solid #ddd", padding: "0.5rem 0" }}>
      <div>
        <strong>{row.symbol}</strong> · Qty {row.qty} · Avg {inr(row.avg_price)} · LTP {ltp === null ? "—" : inr(ltp)}
      </div>
      <div>
        P&amp;L{" "}
        {pnl === null ? "—" : <span style={{ color: pnl < 0 ? LOSS : GAIN }}>{signedInr(pnl)}</span>}{" "}
        <button type="button" onClick={onAction}>{action}</button>
      </div>
    </li>
  );
}
