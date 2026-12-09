"use client";

import { useCallback, useEffect, useState } from "react";
import CopyLink from "@/components/CopyLink";
import { ApiError, admin } from "@/lib/api";
import { istDateTime } from "@/lib/format";
import type { Invite } from "@/lib/types";

export default function InvitesPage() {
  const [invites, setInvites] = useState<Invite[] | null>(null);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Links exist only in this component's state; leaving the page drops them.
  const [created, setCreated] = useState<{ id: string; link: string } | null>(null);
  const [fresh, setFresh] = useState<{ id: string; link: string } | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setInvites(await admin.invites());
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not load invites.");
    }
  }, []);

  useEffect(() => {
    // Loading the list when the page opens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not complete that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  function create(e: React.FormEvent) {
    e.preventDefault();
    void run(async () => {
      const r = await admin.createInvite(name.trim(), email.trim());
      setCreated({ id: r.invite.id, link: r.link });
      setFresh(null);
      setName("");
      setEmail("");
      await load();
    });
  }

  return (
    <main>
      <h1>Invites</h1>
      <form onSubmit={create}>
        <label>
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} required />
        </label>{" "}
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </label>{" "}
        <button type="submit" disabled={busy}>
          Create invite
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {created && <CopyLink key={created.link} link={created.link} />}

      <h2>Pending</h2>
      {invites === null ? (
        <p>Loading…</p>
      ) : invites.length === 0 ? (
        <p>No pending invites.</p>
      ) : (
        <ul>
          {invites.map((i) => (
            <li key={i.id}>
              {i.name} · {i.email} · expires {istDateTime(i.expires_at)}{" "}
              {i.expired && <strong>Expired</strong>}{" "}
              {revoking === i.id ? (
                <span>
                  {`Revoke the invite for ${i.email}? `}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        await admin.revokeInvite(i.id);
                        setRevoking(null);
                        if (fresh?.id === i.id) setFresh(null);
                        if (created?.id === i.id) setCreated(null);
                        await load();
                      })
                    }
                  >
                    Confirm
                  </button>{" "}
                  <button type="button" disabled={busy} onClick={() => setRevoking(null)}>
                    Back
                  </button>
                </span>
              ) : (
                <>
                  {i.expired ? (
                    <>
                      <span>Revoke, then create a new invite.</span>{" "}
                    </>
                  ) : (
                    <>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void run(async () => {
                          const r = await admin.freshLink(i.id);
                          setCreated(null);
                          setFresh({ id: i.id, link: r.link });
                        })
                      }
                    >
                      New link
                    </button>{" "}
                    </>
                  )}
                  <button type="button" disabled={busy} onClick={() => setRevoking(i.id)}>
                    Revoke
                  </button>
                </>
              )}
              {fresh?.id === i.id && <CopyLink key={fresh.link} link={fresh.link} />}
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
