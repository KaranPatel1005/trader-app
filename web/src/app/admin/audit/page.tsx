"use client";

import { useEffect, useState } from "react";
import { ApiError, admin } from "@/lib/api";
import { istDateTime } from "@/lib/format";
import type { AuditRow } from "@/lib/types";

export default function AuditPage() {
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    admin
      .audit(100)
      .then((r) => {
        if (alive) setRows(r);
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof ApiError ? e.detail : "Could not load the audit log.");
      });
    return () => {
      alive = false;
    };
  }, []);

  return (
    <main>
      <h1>Audit</h1>
      {error && <p role="alert">{error}</p>}
      {rows === null ? (
        !error && <p>Loading…</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Actor</th>
              <th>Action</th>
              <th>Target</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{istDateTime(r.at)}</td>
                <td>{r.actor ?? "—"}</td>
                <td>{r.action}</td>
                <td>{r.target ?? "—"}</td>
                <td>
                  <code>{JSON.stringify(r.details)}</code>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
