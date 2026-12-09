"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ApiError, admin } from "@/lib/api";
import { inr } from "@/lib/format";
import { useMe } from "@/lib/session";
import type { AdminUserSummary } from "@/lib/types";

export default function UsersPage() {
  const { me } = useMe();
  const myId = me?.profile.id;
  const [users, setUsers] = useState<AdminUserSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [typed, setTyped] = useState("");

  const load = useCallback(async () => {
    try {
      setUsers(await admin.users());
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not load users.");
    }
  }, []);

  useEffect(() => {
    // Loading the list when the page opens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function run(action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      setDeleting(null);
      setTyped("");
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not complete that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const target = users?.find((u) => u.id === deleting) ?? null;
  const targetName = target ? (target.name ?? target.email ?? target.id) : "";

  return (
    <main>
      <h1>Users</h1>
      {error && <p role="alert">{error}</p>}
      {users === null ? (
        !error && <p>Loading…</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Email</th>
              <th>Role</th>
              <th>Disabled</th>
              <th>Wallet start</th>
              <th>Wallet free</th>
              <th>Resets</th>
              <th>Open orders</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id}>
                <td>
                  <Link href={`/admin/users/${encodeURIComponent(u.id)}`}>{u.name ?? "—"}</Link>
                </td>
                <td>{u.email ?? "—"}</td>
                <td>{u.role}</td>
                <td>{u.disabled ? "Yes" : "No"}</td>
                <td>{u.active_wallet ? inr(Number(u.active_wallet.start_amount)) : "—"}</td>
                <td>{u.active_wallet ? inr(Number(u.active_wallet.free_cash)) : "—"}</td>
                <td>{u.reset_count}</td>
                <td>{u.open_orders}</td>
                <td>
                  {u.id !== myId && (
                    <>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void run(() => (u.disabled ? admin.enable(u.id) : admin.disable(u.id)))}
                      >
                        {u.disabled ? "Enable" : "Disable"}
                      </button>{" "}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => {
                          setDeleting(u.id);
                          setTyped("");
                        }}
                      >
                        Delete
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {target && (
        <section aria-label="Confirm delete">
          <p>{`Type DELETE to remove ${targetName} and all their practice data.`}</p>
          <label>
            Confirmation
            <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </label>{" "}
          <button
            type="button"
            disabled={busy || typed !== "DELETE"}
            onClick={() => void run(() => admin.remove(target.id))}
          >
            Confirm delete
          </button>{" "}
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setDeleting(null);
              setTyped("");
            }}
          >
            Cancel
          </button>
        </section>
      )}
    </main>
  );
}
