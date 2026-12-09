"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { acceptDisclaimer, ApiError } from "@/lib/api";
import { RequireStep, useMe } from "@/lib/session";

function Disclaimer() {
  const router = useRouter();
  const { reload } = useMe();
  const [agreed, setAgreed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function go() {
    setBusy(true);
    setError(null);
    try {
      await acceptDisclaimer();
      await reload();
      router.replace("/start");
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not save. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 560, margin: "0 auto", padding: "1rem" }}>
      <h1>Before you start</h1>
      <ul>
        <li>This is practice with virtual money, for education only.</li>
        <li>It is not investment advice.</li>
        <li>Prices may be delayed.</li>
        <li>Nothing here is a tip to buy or sell.</li>
      </ul>
      <label>
        <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} /> I
        understand this is practice only
      </label>
      {error && <p role="alert">{error}</p>}
      <p>
        <button
          type="button"
          disabled={!agreed || busy}
          onClick={() => void go()}
          style={{ padding: "0.6rem 1.2rem", fontSize: "1rem" }}
        >
          Continue
        </button>
      </p>
    </main>
  );
}

export default function DisclaimerPage() {
  return (
    <RequireStep here="/disclaimer">
      <Disclaimer />
    </RequireStep>
  );
}

