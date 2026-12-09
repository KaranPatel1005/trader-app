"use client";

import { useState } from "react";
import { inrWhole } from "@/lib/format";
import type { WalletLimits } from "@/lib/types";

export default function AmountPicker({
  limits,
  onPick,
  disabled = false,
}: {
  limits: WalletLimits;
  onPick: (amount: number) => void;
  disabled?: boolean;
}) {
  const [custom, setCustom] = useState("");
  const [showError, setShowError] = useState(false);
  const range = `Choose between ${inrWhole(limits.min)} and ${inrWhole(limits.max)}`;

  function submit(e: React.FormEvent) {
    e.preventDefault();
    // Presets read '₹1,00,000', so people type it that way: drop commas, spaces and ₹, then
    // take whole digits only (no hex, exponent or decimals).
    const digits = custom.replace(/[,\s₹]/g, "");
    const n = Number(digits);
    if (!/^\d+$/.test(digits) || n < limits.min || n > limits.max) {
      setShowError(true);
      return;
    }
    setShowError(false);
    onPick(n);
  }

  return (
    <div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
        {limits.presets.map((p) => (
          <button
            key={p}
            type="button"
            disabled={disabled}
            onClick={() => onPick(p)}
            style={{ padding: "0.75rem 1rem", fontSize: "1rem" }}
          >
            {inrWhole(p)}
          </button>
        ))}
      </div>
      <form onSubmit={submit} style={{ marginTop: "1rem" }} noValidate>
        <label>
          Custom amount
          <br />
          <input
            type="text"
            inputMode="numeric"
            value={custom}
            onChange={(e) => {
              setCustom(e.target.value);
              setShowError(false);
            }}
            style={{ padding: "0.5rem", fontSize: "1rem" }}
          />
        </label>{" "}
        <button type="submit" disabled={disabled} style={{ padding: "0.5rem 1rem" }}>
          Use this amount
        </button>
        {showError && <p role="alert">{range}</p>}
      </form>
    </div>
  );
}
