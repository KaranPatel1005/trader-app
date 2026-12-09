"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import AmountPicker from "@/components/AmountPicker";
import { ApiError, admin } from "@/lib/api";
import { inr, inrWhole, istDateTime } from "@/lib/format";
import { useMe } from "@/lib/session";
import type { AdminUserDetail } from "@/lib/types";

export default function UserDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const { me } = useMe();
  const [data, setData] = useState<AdminUserDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [amount, setAmount] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await admin.user(id));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not load this user.");
    }
  }, [id]);

  useEffect(() => {
    // Loading the user when the page opens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function reset() {
    if (amount == null || busy) return;
    setBusy(true);
    setError(null);
    try {
      await admin.resetUserWallet(id, amount);
      setAmount(null);
      setDone(true);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not reset the wallet. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main>
      <p>
        <Link href="/admin/users">Back to users</Link>
      </p>
      {error && <p role="alert">{error}</p>}
      {!data ? (
        !error && <p>Loading…</p>
      ) : (
        <>
          <h1>{data.profile.name ?? data.profile.email ?? "User"}</h1>
          <dl>
            <dt>Email</dt>
            <dd>{data.profile.email ?? "—"}</dd>
            <dt>Role</dt>
            <dd>{data.profile.role}</dd>
            <dt>Disabled</dt>
            <dd>{data.profile.disabled ? "Yes" : "No"}</dd>
            {data.profile.created_at && (
              <>
                <dt>Created</dt>
                <dd>{istDateTime(data.profile.created_at)}</dd>
              </>
            )}
          </dl>

          <h2>Wallets</h2>
          <table>
            <thead>
              <tr>
                <th>Start</th>
                <th>Cash</th>
                <th>Blocked</th>
                <th>Active</th>
              </tr>
            </thead>
            <tbody>
              {data.wallets.map((w) => (
                <tr key={w.id}>
                  <td>{w.start_amount != null ? inr(Number(w.start_amount)) : "—"}</td>
                  <td>{inr(Number(w.cash))}</td>
                  <td>{inr(Number(w.blocked_cash))}</td>
                  <td>{w.active ? "Yes" : "No"}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h2>Latest orders (up to 50)</h2>
          <table>
            <thead>
              <tr>
                <th>Placed</th>
                <th>Symbol</th>
                <th>Side</th>
                <th>Product</th>
                <th>Type</th>
                <th>Qty</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {data.orders.slice(0, 50).map((o) => (
                <tr key={o.id}>
                  <td>{istDateTime(o.placed_at)}</td>
                  <td>{o.symbol}</td>
                  <td>{o.side}</td>
                  <td>{o.product}</td>
                  <td>{o.type}</td>
                  <td>{o.qty}</td>
                  <td>{o.status}</td>
                </tr>
              ))}
            </tbody>
          </table>

          {(
            [
              ["Positions", data.positions],
              ["Holdings", data.holdings],
            ] as const
          ).map(([title, rows]) => (
            <section key={title}>
              <h2>{title}</h2>
              <table>
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th>Qty</th>
                    <th>Average price</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={`${p.wallet_id}-${p.symbol}`}>
                      <td>{p.symbol}</td>
                      <td>{p.qty}</td>
                      <td>{inr(Number(p.avg_price))}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          ))}

          <h2>Lesson progress</h2>
          <table>
            <thead>
              <tr>
                <th>Lesson</th>
                <th>Status</th>
                <th>Quiz score</th>
              </tr>
            </thead>
            <tbody>
              {data.lesson_progress.map((l) => (
                <tr key={l.lesson_slug}>
                  <td>{l.lesson_slug}</td>
                  <td>{l.status}</td>
                  <td>{l.quiz_score ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <section>
            <h2>Reset wallet for them</h2>
            {id === me?.profile.id ? (
              <p>
                This is your own account. Reset your wallet from <Link href="/wallet">Wallet</Link>.
              </p>
            ) : (
              <>
            <p>Pick the amount you would really trade.</p>
            {amount == null ? (
              me && (
                <AmountPicker
                  limits={me.wallet_limits}
                  disabled={busy}
                  onPick={(a) => {
                    setDone(false);
                    setError(null);
                    setAmount(a);
                  }}
                />
              )
            ) : (
              <div>
                <p>{`Reset this user's wallet to ${inrWhole(amount)}? Their old orders and trades are kept in their history.`}</p>
                <button type="button" disabled={busy} onClick={() => void reset()}>
                  Confirm
                </button>{" "}
                <button type="button" disabled={busy} onClick={() => setAmount(null)}>
                  Back
                </button>
              </div>
            )}
            {done && <p role="status">The wallet was reset.</p>}
              </>
            )}
          </section>
        </>
      )}
    </main>
  );
}
