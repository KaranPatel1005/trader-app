"use client";

import { useState, type FormEvent } from "react";
import { ApiError, admin } from "@/lib/api";
import type { CorporateActionRequest } from "@/lib/types";

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

/** How the price moves when every lot is multiplied by num/den shares (price * den/num). */
function priceMove(num: number, den: number): string {
  const g = gcd(num, den);
  const n = num / g;
  const d = den / g;
  if (d === 1) return `divided by ${n}`;
  if (n === 1) return `multiplied by ${d}`;
  return `multiplied by ${d}/${n}`;
}

const plural = (n: number) => (n === 1 ? "share" : "shares");

function describe(kind: "split" | "bonus", symbol: string, a: number, b: number, num: number, den: number): string {
  const head = `Apply a ${kind} to ${symbol} for every user? `;
  const move = `the price is ${priceMove(num, den)}.`;
  if (kind === "split") {
    return `${head}Every ${b} ${plural(b)} ${b === 1 ? "becomes" : "become"} ${a} and ${move}`;
  }
  // bonus: a = free shares, b = shares held
  return `${head}Every ${b} ${plural(b)} held gets ${a} free ${plural(a)}, so holdings become ${num} for every ${den} and ${move}`;
}

type Pending = { request: CorporateActionRequest; text: string };

const MAYBE_APPLIED = "This may already have been applied. Check the Audit page before trying again.";

export default function CorporateActionsPage() {
  const [symbol, setSymbol] = useState("");
  const [kind, setKind] = useState<"split" | "bonus">("split");
  const [first, setFirst] = useState(""); // split: shares before; bonus: shares held
  const [second, setSecond] = useState(""); // split: shares after; bonus: free shares
  const [exDate, setExDate] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  function whole(text: string): number | null {
    const n = Number(text);
    return text.trim() !== "" && Number.isInteger(n) && n >= 1 ? n : null;
  }

  function review(e: FormEvent) {
    e.preventDefault();
    setDone(null);
    const sym = symbol.trim().toUpperCase();
    const f = whole(first);
    const s = whole(second);
    if (!sym) return setError("Enter a symbol.");
    if (f === null || s === null) return setError("Enter whole numbers of 1 or more.");
    if (!exDate) return setError("Pick the ex-date.");
    let num: number;
    let den: number;
    if (kind === "split") {
      if (f === s) return setError("The share counts before and after must differ.");
      num = s; // shares after
      den = f; // shares before
    } else {
      num = f + s; // held + bonus
      den = f;
    }
    setError(null);
    setPending({
      request: { symbol: sym, kind, ratio_num: num, ratio_den: den, ex_date: exDate },
      text: describe(kind, sym, s, f, num, den),
    });
  }

  async function confirm() {
    if (busy || !pending) return;
    setBusy(true);
    setError(null);
    try {
      const res = await admin.corporateAction(pending.request);
      const n =
        res !== null && typeof res === "object" && "holdings_changed" in res
          ? Number((res as { holdings_changed: unknown }).holdings_changed)
          : null;
      setDone(n === null || !Number.isFinite(n) ? "Applied." : `Applied. ${n} ${n === 1 ? "holding" : "holdings"} changed.`);
      setPending(null);
      // A fresh form: Review then Confirm again must not resend the same action.
      setSymbol("");
      setFirst("");
      setSecond("");
      setExDate("");
    } catch (e) {
      if (e instanceof ApiError && e.status !== 0) {
        setError(e.detail); // a plain refusal: nothing was applied
      } else {
        // Offline or cut short: the request may have reached the backend and been applied.
        setPending(null);
        setError(MAYBE_APPLIED);
      }
    } finally {
      setBusy(false);
    }
  }

  const split = kind === "split";
  return (
    <main>
      <h1>Corporate actions</h1>
      {pending ? (
        <section aria-label="Confirm corporate action">
          <p>{pending.text}</p>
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
            {split ? (
              <>
                Every{" "}
                <label>
                  <input aria-label="Shares before" value={first} onChange={(e) => setFirst(e.target.value)} />
                </label>{" "}
                share(s) become{" "}
                <label>
                  <input aria-label="Shares after" value={second} onChange={(e) => setSecond(e.target.value)} />
                </label>{" "}
                shares
              </>
            ) : (
              <>
                <label>
                  <input aria-label="Bonus shares" value={second} onChange={(e) => setSecond(e.target.value)} />
                </label>{" "}
                free share(s) for every{" "}
                <label>
                  <input aria-label="Shares held" value={first} onChange={(e) => setFirst(e.target.value)} />
                </label>{" "}
                held
              </>
            )}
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
