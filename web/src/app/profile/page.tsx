"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import AppShell from "@/components/AppShell";
import { validateNewPassword } from "@/lib/password";
import { RequireStep, useMe } from "@/lib/session";
import { supabase } from "@/lib/supabase";

function Profile() {
  const router = useRouter();
  const { me } = useMe();
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function change(e: React.FormEvent) {
    e.preventDefault();
    setDone(false);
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
      setPassword("");
      setAgain("");
      setDone(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not change the password.");
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    await supabase.auth.signOut();
    router.replace("/login");
  }

  return (
    <main style={{ maxWidth: 420 }}>
      <h1>Profile</h1>
      <p>
        <strong>{me?.profile.name ?? "Learner"}</strong>
        <br />
        {me?.profile.email}
      </p>
      <h2>Change password</h2>
      <form onSubmit={change} style={{ display: "grid", gap: "0.75rem" }}>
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
        {done && <p role="status">Password changed.</p>}
        <button type="submit" disabled={busy} style={{ padding: "0.6rem", fontSize: "1rem" }}>
          Change password
        </button>
      </form>
      <p style={{ marginTop: "2rem" }}>
        <button type="button" onClick={() => void signOut()} style={{ padding: "0.6rem 1rem" }}>
          Sign out
        </button>
      </p>
    </main>
  );
}

export default function ProfilePage() {
  return (
    <RequireStep>
      <AppShell>
        <Profile />
      </AppShell>
    </RequireStep>
  );
}
