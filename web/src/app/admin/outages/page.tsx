"use client";

import { useEffect, useState } from "react";
import { ApiError, admin } from "@/lib/api";
import { istDateTime } from "@/lib/format";
import type { Outage } from "@/lib/types";

export default function OutagesPage() {
  const [rows, setRows] = useState<Outage[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    admin
      .outages(50)
      .then((r) => {
        if (alive) setRows(r);
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof ApiError ? e.detail : "Could not load outages.");
      });
    return () => {
      alive = false;
    };
  }, []);

  return (
    <main>
      <h1>Outages</h1>
      {error && <p role="alert">{error}</p>}
      {rows === null ? (
        !error && <p>Loading…</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Started</th>
              <th>Ended</th>
              <th>Symbols</th>
              <th>Caught up</th>
              <th>Problems</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const needsAttention = !!r.problems && !r.caught_up_at;
              return (
                <tr key={r.id} style={needsAttention ? { background: "#fff3cd" } : undefined}>
                  <td>{istDateTime(r.started_at)}</td>
                  <td>{istDateTime(r.ended_at)}</td>
                  <td>{r.symbols.join(", ")}</td>
                  <td>{r.caught_up_at ? istDateTime(r.caught_up_at) : "—"}</td>
                  <td>
                    {r.problems ?? "—"}
                    {needsAttention && <strong> Needs attention</strong>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </main>
  );
}
