"use client";

import { useEffect, useState } from "react";
import AmountPicker from "@/components/AmountPicker";
import AppShell from "@/components/AppShell";
import { ApiError, resetWallet } from "@/lib/api";
import { inr, inrWhole } from "@/lib/format";
import { RequireStep, useMe } from "@/lib/session";

function Wallet() {
  const { me, reload } = useMe();
  const [amount, setAmount] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  // /me is read at sign-in; re-read it so cash, blocked cash and the reset count are current.
  useEffect(() => {
    void reload();
  }, [reload]);
  if (!me?.wallet) return null;
  const w = me.wallet;

  async function confirm() {
    if (amount == null) return;
    setBusy(true);
    setError(null);
    try {
      await resetWallet(amount);
      await reload();
      setAmount(null);
      setDone(true);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not reset your wallet. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 560, margin: "0 auto" }}>
      <h1>Wallet</h1>
      <dl>
        <dt>Start</dt>
        <dd>{w.start_amount != null ? inr(w.start_amount) : "—"}</dd>
        <dt>Cash</dt>
        <dd>{inr(w.cash)}</dd>
        <dt>Blocked</dt>
        <dd>{inr(w.blocked_cash)}</dd>
        <dt>Free</dt>
        <dd>{inr(w.free_cash ?? w.cash - w.blocked_cash)}</dd>
      </dl>
      <p>
        Reset count: <strong>{me.reset_count}</strong>
      </p>

      <section>
        <h2>Reset practice wallet</h2>
        <p>Pick the amount you would really trade.</p>
        {amount == null ? (
          <AmountPicker
            limits={me.wallet_limits}
            onPick={(a) => {
              setDone(false);
              setError(null);
              setAmount(a);
            }}
          />
        ) : (
          <div>
            <p>{`Start again with ${inrWhole(amount)}? Your old orders and trades are kept in your history.`}</p>
            <button type="button" disabled={busy} onClick={() => void confirm()}>
              Confirm
            </button>{" "}
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setAmount(null);
                setError(null);
              }}
            >
              Back
            </button>
          </div>
        )}
        {error && <p role="alert">{error}</p>}
        {done && <p role="status">Your practice wallet was reset.</p>}
      </section>
    </main>
  );
}

export default function WalletPage() {
  return (
    <RequireStep>
      <AppShell>
        <Wallet />
      </AppShell>
    </RequireStep>
  );
}
