"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { ApiError, openWallet } from "@/lib/api";
import AmountPicker from "@/components/AmountPicker";
import { RequireStep, useMe } from "@/lib/session";

function Start() {
  const router = useRouter();
  const { me, reload } = useMe();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!me) return null;

  async function pick(amount: number) {
    setBusy(true);
    setError(null);
    try {
      await openWallet(amount);
      await reload();
      router.replace("/");
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not open your wallet. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 560, margin: "0 auto", padding: "1rem" }}>
      <h1>Choose your practice amount</h1>
      <p>Pick the amount you would really trade.</p>
      <AmountPicker limits={me.wallet_limits} onPick={(a) => void pick(a)} disabled={busy} />
      {error && <p role="alert">{error}</p>}
    </main>
  );
}

export default function StartPage() {
  return (
    <RequireStep here="/start">
      <Start />
    </RequireStep>
  );
}
