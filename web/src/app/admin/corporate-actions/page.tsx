"use client";

import { useState, type FormEvent } from "react";
import { ApiError, admin } from "@/lib/api";
import type { CorporateActionRequest } from "@/lib/types";

export default function CorporateActionsPage() {
  const [symbol, setSymbol] = useState("");
  const [kind, setKind] = useState<"split" | "bonus">("split");
  const [num, setNum] = useState("");
  const [den, setDen] = useState("");
  const [exDate, setExDate] = useState("");
  const [pending, setPending] = useState<CorporateActionRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  function review(e: FormEvent) {
    e.preventDefault();
    setDone(null);
    const n = Number(num);
    const d = Number(den);
    const sym = symbol.trim().toUpperCase();
    if (!sym || !Number.isInteger(n) || !Number.isInteger(d) || num.trim() === "" || den.trim() === "") {
      setError("Enter a symbol and a ratio of two whole numbers.");
      return;
    }
    if (!exDate) {
      setError("Pick the ex-date.");
      return;
    }
    setError(null);
    setPending({ symbol: sym, kind, ratio_num: n, ratio_den: d, ex_date: exDate });
  }

  async function confirm() {
    if (busy || !pending) return;
    setBusy(true);
    setError(null);
    try {
      await admin.corporateAction(pending);
      setDone(`Applied a ${pending.ratio_num}:${pending.ratio_den} ${pending.kind} to ${pending.symbol}.`);
      setPending(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not apply that. Check before trying again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main>
      <h1>Corporate actions</h1>
      {pending ? (
        <section aria-label="Confirm corporate action">
          <p>{`Apply a ${pending.ratio_num}:${pending.ratio_den} ${pending.kind} to ${pending.symbol} for every user?`}</p>
          <button type="button" disabled={busy} onClick={() => void confirm()}>
            Confirm
          </button>{" "}
          <button type="button" disabled={busy} onClick={() => setPending(null)}>
            Back
          </button>
        </section>
      ) : (
        <form onSubmit={review}>
          <p>
            <label>
              Symbol <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
            </label>
          </p>
          <p>
            <label>
              Kind{" "}
              <select value={kind} onChange={(e) => setKind(e.target.value as "split" | "bonus")}>
                <option value="split">Split</option>
                <option value="bonus">Bonus</option>
              </select>
            </label>
          </p>
          <p>
            <label>
              Ratio numerator <input value={num} onChange={(e) => setNum(e.target.value)} />
            </label>
            {" : "}
            <label>
              Ratio denominator <input value={den} onChange={(e) => setDen(e.target.value)} />
            </label>
          </p>
          <p>
            <label>
              Ex-date <input type="date" value={exDate} onChange={(e) => setExDate(e.target.value)} />
            </label>
          </p>
          <button type="submit">Review</button>
        </form>
      )}
      {done && <p role="status">{done}</p>}
      {error && <p role="alert">{error}</p>}
    </main>
  );
}
