"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { me as fetchMe } from "@/lib/api";
import { validateNewPassword } from "@/lib/password";
import { nextStep, useSession } from "@/lib/session";
import { supabase } from "@/lib/supabase";

const EXPIRED = "This invite link has expired or was already used. Ask the admin for a new one.";

export default function WelcomePage() {
  const router = useRouter();
  const { session, loading } = useSession();
  // The hash is read once, on mount; supabase-js may clear it after handling it.
  const [hashError, setHashError] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Once Supabase has the password, never show the form again: a resubmit of the same
  // password is refused ("should be different"), which would strand the learner here.
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setHashError(params.has("error") || params.has("error_code") || params.has("error_description"));
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const problem = validateNewPassword(password, again);
    if (problem) {
      setError(problem);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const { error: err } = await supabase.auth.updateUser({ password });
      if (err) {
        setError(err.message);
        return;
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save the password.");
      return;
    } finally {
      setBusy(false);
    }
    setSaved(true);
    await goOn();
  }

  /** Off to the step this account owes (disclaimer, start or home). */
  async function goOn() {
    setBusy(true);
    setError(null);
    try {
      const account = await fetchMe();
      router.replace(nextStep(account, true) ?? "/");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load your account.");
    } finally {
      setBusy(false);
    }
  }

  if (hashError === null || loading) {
    return (
      <main style={{ padding: "1rem" }}>
        <p>Checking your invite…</p>
      </main>
    );
  }

  if (hashError || !session) {
    return (
      <main style={{ maxWidth: 420, margin: "0 auto", padding: "1rem" }}>
        <h1>Welcome</h1>
        <p role="alert">{EXPIRED}</p>
        <p>
          <Link href="/login">Go to sign in</Link>
        </p>
      </main>
    );
  }

  if (saved) {
    return (
      <main style={{ maxWidth: 420, margin: "0 auto", padding: "1rem" }}>
        <h1>Welcome</h1>
        <p role="status">Password saved.</p>
        {error && <p role="alert">{error}</p>}
        <button type="button" disabled={busy} onClick={() => void goOn()} style={{ padding: "0.6rem", fontSize: "1rem" }}>
          Continue
        </button>
      </main>
    );
  }

  return (
    <main style={{ maxWidth: 420, margin: "0 auto", padding: "1rem" }}>
      <h1>Set your password</h1>
      <form onSubmit={submit} style={{ display: "grid", gap: "0.75rem" }}>
        <label>
          New password
          <br />
          <input
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            style={{ width: "100%", padding: "0.5rem", fontSize: "1rem" }}
          />
        </label>
        <label>
          Type it again
          <br />
          <input
            type="password"
            autoComplete="new-password"
            value={again}
            onChange={(e) => setAgain(e.target.value)}
            style={{ width: "100%", padding: "0.5rem", fontSize: "1rem" }}
          />
        </label>
        {error && <p role="alert">{error}</p>}
        <button type="submit" disabled={busy} style={{ padding: "0.6rem", fontSize: "1rem" }}>
          Save password
        </button>
      </form>
    </main>
  );
}
