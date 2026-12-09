const TZ = "Asia/Kolkata";

const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const moneyWhole = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

/** ₹1,00,000.00 (two decimals, Indian grouping). */
export function inr(n: number): string {
  return money.format(n);
}

/** ₹50,000 (whole rupees, for presets and limits). */
export function inrWhole(n: number): string {
  return moneyWhole.format(n);
}

function istParts(iso: string): Record<string, string> {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: TZ,
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso));
  return Object.fromEntries(parts.map((p) => [p.type, p.value]));
}

/** HH:mm in IST, whatever the device time zone. */
export function istTime(iso: string): string {
  const p = istParts(iso);
  return `${p.hour}:${p.minute}`;
}

/** e.g. "9 Dec, 15:10 IST". */
export function istDateTime(iso: string): string {
  const p = istParts(iso);
  return `${p.day} ${p.month}, ${p.hour}:${p.minute} IST`;
}
