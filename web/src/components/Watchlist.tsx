"use client";

import { useEffect, useState } from "react";
import { market as fetchMarket } from "@/lib/api";
import { inr } from "@/lib/format";
import { usePlayground } from "@/lib/store";

type Dir = "up" | "down" | null;

/** One row. Remembers the previous LTP it saw, to show a ▲/▼ against it. */
function Row({
  symbol,
  selected,
  editing,
  onSelect,
  onRemove,
}: {
  symbol: string;
  selected: boolean;
  editing: boolean;
  onSelect: () => void;
  onRemove: () => void;
}) {
  const { prices } = usePlayground();
  const price = prices[symbol];
  const ltp = price?.ltp ?? null;
  const [seen, setSeen] = useState<{ ltp: number | null; dir: Dir }>({ ltp, dir: null });
  if (seen.ltp !== ltp) {
    const dir: Dir =
      ltp !== null && seen.ltp !== null ? (ltp > seen.ltp ? "up" : ltp < seen.ltp ? "down" : seen.dir) : seen.dir;
    setSeen({ ltp, dir });
  }
  const stale = price?.stale === true;
  return (
    <li style={{ display: "flex", alignItems: "center", borderBottom: "1px solid #eee" }}>
      <button
        type="button"
        onClick={onSelect}
        aria-current={selected ? "true" : undefined}
        title={stale ? "Price not live right now" : undefined}
        style={{
          flex: 1,
          display: "flex",
          justifyContent: "space-between",
          gap: "0.5rem",
          padding: "0.7rem 0.5rem",
          background: selected ? "#eef3ff" : "transparent",
          border: 0,
          font: "inherit",
          color: stale ? "#999" : "inherit",
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span>{symbol}</span>
        <span>
          {ltp === null ? "-" : inr(ltp)}{" "}
          {seen.dir === "up" && <span style={{ color: stale ? "#999" : "#16794c" }} aria-label="up">▲</span>}
          {seen.dir === "down" && <span style={{ color: stale ? "#999" : "#b42318" }} aria-label="down">▼</span>}
        </span>
      </button>
      {editing && (
        <button type="button" onClick={onRemove} aria-label={`Remove ${symbol}`} style={{ padding: "0.4rem 0.6rem" }}>
          Remove
        </button>
      )}
    </li>
  );
}

export default function Watchlist() {
  const { watchlist, setWatchlist, selected, select } = usePlayground();
  const [editing, setEditing] = useState(false);
  const [query, setQuery] = useState("");
  const [universe, setUniverse] = useState<string[]>([]);

  useEffect(() => {
    if (!editing || universe.length > 0) return;
    let cancelled = false;
    fetchMarket().then(
      (m) => {
        if (!cancelled) setUniverse(m.universe.map((q) => q.symbol));
      },
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [editing, universe.length]);

  const q = query.trim().toUpperCase();
  const matches =
    q === "" ? [] : universe.filter((s) => s.includes(q) && !watchlist.includes(s)).slice(0, 8);

  return (
    <section aria-label="Watchlist" data-tour="watchlist">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2 style={{ fontSize: "1.1rem", margin: "0.5rem 0" }}>Watchlist</h2>
        <button type="button" onClick={() => setEditing((e) => !e)} style={{ padding: "0.4rem 0.8rem" }}>
          {editing ? "Done" : "Edit"}
        </button>
      </div>
      {editing && (
        <div style={{ marginBottom: "0.5rem" }}>
          <input
            aria-label="Search symbols"
            placeholder="Search symbols"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ width: "100%", padding: "0.5rem", boxSizing: "border-box" }}
          />
          <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {matches.map((s) => (
              <li key={s}>
                <button
                  type="button"
                  onClick={() => {
                    setWatchlist([...watchlist, s]);
                    setQuery("");
                  }}
                  style={{ padding: "0.4rem 0.6rem", width: "100%", textAlign: "left" }}
                >
                  Add {s}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {watchlist.length === 0 ? (
        <p>Your watchlist is empty. Tap Edit to add symbols.</p>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
          {watchlist.map((s) => (
            <Row
              key={s}
              symbol={s}
              selected={s === selected}
              editing={editing}
              onSelect={() => select(s)}
              onRemove={() => setWatchlist(watchlist.filter((x) => x !== s))}
            />
          ))}
        </ul>
      )}
    </section>
  );
}
