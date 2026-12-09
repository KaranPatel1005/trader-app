"use client";

import { useEffect, useState, type ReactNode } from "react";
import { ApiError, admin } from "@/lib/api";

type Obj = Record<string, unknown>;

function isObj(v: unknown): v is Obj {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

class FormError extends Error {}

/** A number from a field; a FormError (shown inline, no API call) when it is not one. */
function num(text: string, what: string): number {
  const t = text.trim();
  const n = Number(t);
  if (t === "" || !Number.isFinite(n)) throw new FormError(`${what} must be a number.`);
  return n;
}

function time(text: string, what: string): string {
  const t = text.trim();
  if (!/^\d{2}:\d{2}$/.test(t)) throw new FormError(`${what} must be a time as HH:MM.`);
  return t;
}

/** One settings card: `build` turns the fields into the exact value the backend validates. */
function Card({
  title,
  settingKey,
  build,
  children,
}: {
  title: string;
  settingKey: string;
  build: () => unknown;
  children: ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function save() {
    if (busy) return;
    setSaved(false);
    let value: unknown;
    try {
      value = build();
    } catch (e) {
      setError(e instanceof FormError ? e.message : "Could not read those values.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await admin.putSetting(settingKey, value);
      setSaved(true);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not save that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label={title} style={{ marginBottom: "1.5rem" }}>
      <h2>{title}</h2>
      {children}
      <p>
        <button type="button" disabled={busy} onClick={() => void save()}>
          Save
        </button>
        {saved && <span role="status"> Saved.</span>}
      </p>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

function UniverseCard({ value }: { value: unknown }) {
  const [text, setText] = useState(Array.isArray(value) ? value.join("\n") : "");
  return (
    <Card
      title="Universe"
      settingKey="universe"
      build={() =>
        text
          .split("\n")
          .map((s) => s.trim())
          .filter((s) => s !== "")
      }
    >
      <label>
        Symbols, one per line
        <br />
        <textarea rows={8} value={text} onChange={(e) => setText(e.target.value)} />
      </label>
    </Card>
  );
}

function WalletCard({ value }: { value: unknown }) {
  const v = isObj(value) ? value : {};
  const [min, setMin] = useState(String(v.min ?? ""));
  const [max, setMax] = useState(String(v.max ?? ""));
  const [presets, setPresets] = useState(Array.isArray(v.presets) ? v.presets.join(", ") : "");
  return (
    <Card
      title="Wallet limits"
      settingKey="wallet_limits"
      build={() => ({
        min: num(min, "Min"),
        max: num(max, "Max"),
        presets: presets.trim() === "" ? [] : presets.split(",").map((p) => num(p, "Each preset")),
      })}
    >
      <p>
        <label>
          Min <input value={min} onChange={(e) => setMin(e.target.value)} />
        </label>{" "}
        <label>
          Max <input value={max} onChange={(e) => setMax(e.target.value)} />
        </label>
      </p>
      <p>
        <label>
          Presets <input value={presets} onChange={(e) => setPresets(e.target.value)} />
        </label>{" "}
        (comma list)
      </p>
    </Card>
  );
}

const RATE_FIELDS: [string, string][] = [
  ["brokerage_pct", "Brokerage %"],
  ["brokerage_cap_inr", "Brokerage cap ₹"],
  ["stt_buy_pct", "STT buy %"],
  ["stt_sell_pct", "STT sell %"],
  ["exchange_txn_pct", "Exchange charge %"],
  ["sebi_per_crore_inr", "SEBI ₹ per crore"],
  ["stamp_buy_pct", "Stamp duty buy %"],
  ["gst_pct", "GST %"],
];

function initialRates(v: unknown): Record<string, string> {
  const o = isObj(v) ? v : {};
  return Object.fromEntries(RATE_FIELDS.map(([k]) => [k, String(o[k] ?? "")]));
}

function ChargesCard({ value }: { value: unknown }) {
  const v = isObj(value) ? value : {};
  const [intraday, setIntraday] = useState(initialRates(v.intraday));
  const [delivery, setDelivery] = useState(initialRates(v.delivery));

  function rates(r: Record<string, string>, what: string): Record<string, number> {
    return Object.fromEntries(
      RATE_FIELDS.map(([k, label]) => [k, num(r[k], `${what} ${label}`)]),
    );
  }

  function group(
    name: string,
    r: Record<string, string>,
    set: (r: Record<string, string>) => void,
  ) {
    return (
      <fieldset>
        <legend>{name}</legend>
        {RATE_FIELDS.map(([k, label]) => (
          <p key={k}>
            <label>
              {label}{" "}
              <input
                aria-label={`${name} ${label}`}
                value={r[k]}
                onChange={(e) => set({ ...r, [k]: e.target.value })}
              />
            </label>
          </p>
        ))}
      </fieldset>
    );
  }

  return (
    <Card
      title="Charges"
      settingKey="charges"
      build={() => ({
        intraday: rates(intraday, "Intraday"),
        delivery: rates(delivery, "Delivery"),
      })}
    >
      <p>Estimated rates</p>
      {group("Intraday", intraday, setIntraday)}
      {group("Delivery", delivery, setDelivery)}
    </Card>
  );
}

function TimesCard({ value }: { value: unknown }) {
  const v = isObj(value) ? value : {};
  const [cutoff, setCutoff] = useState(String(v.entry_cutoff ?? ""));
  const [squareoff, setSquareoff] = useState(String(v.squareoff ?? ""));
  return (
    <Card
      title="Intraday times"
      settingKey="mis_times"
      build={() => ({
        entry_cutoff: time(cutoff, "Entry cutoff"),
        squareoff: time(squareoff, "Square-off"),
      })}
    >
      <p>
        <label>
          Entry cutoff (HH:MM) <input value={cutoff} onChange={(e) => setCutoff(e.target.value)} />
        </label>{" "}
        <label>
          Square-off (HH:MM){" "}
          <input value={squareoff} onChange={(e) => setSquareoff(e.target.value)} />
        </label>
      </p>
    </Card>
  );
}

function InviteDaysCard({ value }: { value: unknown }) {
  const [days, setDays] = useState(String(value ?? ""));
  return (
    <Card title="Invite days" settingKey="invite_days" build={() => num(days, "Invite days")}>
      <label>
        Days an invite stays valid <input value={days} onChange={(e) => setDays(e.target.value)} />
      </label>
    </Card>
  );
}

export default function SettingsPage() {
  const [settings, setSettings] = useState<Obj | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    admin
      .settings()
      .then((s) => {
        if (alive) setSettings(isObj(s) ? s : {});
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof ApiError ? e.detail : "Could not load settings.");
      });
    return () => {
      alive = false;
    };
  }, []);

  return (
    <main>
      <h1>Settings</h1>
      {error && <p role="alert">{error}</p>}
      {settings === null ? (
        !error && <p>Loading…</p>
      ) : (
        <>
          {"universe" in settings && <UniverseCard value={settings.universe} />}
          {"wallet_limits" in settings && <WalletCard value={settings.wallet_limits} />}
          {"charges" in settings && <ChargesCard value={settings.charges} />}
          {"mis_times" in settings && <TimesCard value={settings.mis_times} />}
          {"invite_days" in settings && <InviteDaysCard value={settings.invite_days} />}
        </>
      )}
    </main>
  );
}
