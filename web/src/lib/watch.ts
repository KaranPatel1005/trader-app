import { MAX_WATCH } from "./live";

const KEY = "tp.watchlist";
const DEFAULT_COUNT = 10;

/** The saved watchlist without symbols that left the universe; the first 10 by default. */
export function loadWatchlist(universe: string[]): string[] {
  const fallback = universe.slice(0, DEFAULT_COUNT);
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(KEY);
    if (raw === null) return fallback;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return fallback;
    const known = new Set(universe);
    const out: string[] = [];
    for (const s of parsed) {
      if (typeof s === "string" && known.has(s) && !out.includes(s)) out.push(s);
    }
    return out;
  } catch {
    return fallback;
  }
}

export function saveWatchlist(list: string[]): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX_WATCH)));
  } catch {
    // Storage full or blocked: the list just is not remembered.
  }
}

/** Symbols to stream: selected, positions, holdings, open orders, watchlist; deduped, max 50. */
export function watchSet(p: {
  selected: string | null;
  positions: string[];
  holdings: string[];
  openOrders: string[];
  watchlist: string[];
}): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const all = [...(p.selected ? [p.selected] : []), ...p.positions, ...p.holdings, ...p.openOrders, ...p.watchlist];
  for (const s of all) {
    if (!seen.has(s)) {
      seen.add(s);
      out.push(s);
    }
  }
  return out.slice(0, MAX_WATCH);
}
