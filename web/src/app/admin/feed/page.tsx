"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, admin, health } from "@/lib/api";
import { istDateTime } from "@/lib/format";
import type { FeedStatus } from "@/lib/types";

const REFRESH_MS = 10_000;

function flag(v: unknown, key: string): boolean | null {
  if (v !== null && typeof v === "object" && key in v) {
    const x = (v as Record<string, unknown>)[key];
    if (typeof x === "boolean") return x;
  }
  return null;
}

const yesNo = (v: boolean | null) => (v === null ? "—" : v ? "Yes" : "No");

export default function FeedPage() {
  const [feed, setFeed] = useState<FeedStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const f = await admin.feed();
      if (!alive.current) return;
      setFeed(f);
      setError(null);
    } catch (e) {
      if (alive.current) setError(e instanceof ApiError ? e.detail : "Could not refresh the feed.");
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    // Loading the status when the page opens, then every 10 seconds.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    const timer = setInterval(() => void load(), REFRESH_MS);
    health()
      .then((h) => {
        if (alive.current) setWarning(h.calendar_warning);
      })
      .catch(() => undefined);
    return () => {
      alive.current = false;
      clearInterval(timer);
    };
  }, [load]);

  async function toggle() {
    if (busy || !feed) return;
    setBusy(true);
    setError(null);
    try {
      const f = await admin.switchFeed(!feed.enabled);
      if (!alive.current) return;
      setFeed(f);
      setConfirming(false);
    } catch (e) {
      if (alive.current) setError(e instanceof ApiError ? e.detail : "Could not switch the feed.");
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const loggedIn = feed ? flag(feed.login, "logged_in") : null;
  const connected = feed ? flag(feed.live, "connected") : null;

  return (
    <main>
      <h1>Feed health</h1>
      {warning && <p role="status">{warning}</p>}
      {error && <p role="alert">{error}</p>}
      {feed === null ? (
        !error && <p>Loading…</p>
      ) : (
        <>
          {loggedIn === false && (
            <p role="alert" style={{ color: "red" }}>
              Price feed not logged in
            </p>
          )}
          <dl>
            <dt>Feed enabled</dt>
            <dd>{yesNo(feed.enabled)}</dd>
            <dt>Provider</dt>
            <dd>{feed.provider}</dd>
            <dt>Last tick</dt>
            <dd>{feed.last_tick_at ? istDateTime(feed.last_tick_at) : "—"}</dd>
            <dt>Ticks in the last minute</dt>
            <dd>{feed.ticks_last_minute}</dd>
            <dt>Requests in the last minute</dt>
            <dd>{`${feed.requests_last_minute} of ${feed.request_limit_per_minute}`}</dd>
            <dt>Stale symbols</dt>
            <dd>{feed.stale_symbols.length ? feed.stale_symbols.join(", ") : "None"}</dd>
            <dt>Delayed</dt>
            <dd>{yesNo(feed.delayed)}</dd>
            <dt>Logged in</dt>
            <dd>{yesNo(loggedIn)}</dd>
            <dt>Live connection</dt>
            <dd>{yesNo(connected)}</dd>
          </dl>
          {confirming ? (
            <section aria-label="Confirm feed switch">
              <p>
                {feed.enabled
                  ? "Turn the price feed off for every user?"
                  : "Turn the price feed on for every user?"}
              </p>
              <button type="button" disabled={busy} onClick={() => void toggle()}>
                Confirm
              </button>{" "}
              <button type="button" disabled={busy} onClick={() => setConfirming(false)}>
                Back
              </button>
            </section>
          ) : (
            <button type="button" disabled={busy} onClick={() => setConfirming(true)}>
              {feed.enabled ? "Turn feed off" : "Turn feed on"}
            </button>
          )}
        </>
      )}
    </main>
  );
}
