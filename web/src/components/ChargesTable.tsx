import { inr } from "@/lib/format";

type Leg = Record<string, number>;

const LABELS: Record<string, string> = {
  brokerage: "Brokerage",
  stt: "STT",
  exchange_txn: "Exchange",
  exchange: "Exchange",
  sebi: "SEBI",
  stamp: "Stamp",
  gst: "GST",
  total: "Total",
};

function label(key: string): string {
  if (LABELS[key]) return LABELS[key];
  const s = key.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const r2 = (n: number) => Math.round(n * 100) / 100;
const cell = (n: number | undefined) => (n === undefined ? "—" : inr(n));
const th = { textAlign: "left" as const, padding: "0.25rem 0.5rem" };
const td = { textAlign: "right" as const, padding: "0.25rem 0.5rem" };

/** Every key of both legs' charges json, then a total row (buy.total + sell.total). */
export default function ChargesTable({ buy, sell }: { buy: Leg; sell: Leg }) {
  const keys = [...new Set([...Object.keys(buy), ...Object.keys(sell)])].filter((k) => k !== "total");
  const bt = buy.total ?? 0;
  const st = sell.total ?? 0;
  return (
    <table style={{ borderCollapse: "collapse", width: "100%", maxWidth: 520 }}>
      <caption style={{ textAlign: "left", fontWeight: 600, marginBottom: "0.25rem" }}>Estimated charges</caption>
      <thead>
        <tr>
          <th scope="col" style={th}>Charge</th>
          <th scope="col" style={td}>Buy</th>
          <th scope="col" style={td}>Sell</th>
          <th scope="col" style={td}>Both</th>
        </tr>
      </thead>
      <tbody>
        {keys.map((k) => (
          <tr key={k}>
            <th scope="row" style={th}>{label(k)}</th>
            <td style={td}>{cell(buy[k])}</td>
            <td style={td}>{cell(sell[k])}</td>
            <td style={td}>{inr(r2((buy[k] ?? 0) + (sell[k] ?? 0)))}</td>
          </tr>
        ))}
        <tr style={{ fontWeight: 700, borderTop: "1px solid currentColor" }}>
          <th scope="row" style={th}>Total</th>
          <td style={td}>{inr(bt)}</td>
          <td style={td}>{inr(st)}</td>
          <td style={td}>{inr(r2(bt + st))}</td>
        </tr>
      </tbody>
    </table>
  );
}
