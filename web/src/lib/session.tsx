"use client";

import type { Session } from "@supabase/supabase-js";
import { useRouter } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import AppShell from "@/components/AppShell";
import { ApiError, connection, me as fetchMe, OFFLINE_COPY } from "./api";
import { supabase } from "./supabase";
import type { Me } from "./types";

export type Step = "/login" | "/disclaimer" | "/start";

/** Where a signed-in page must send this person first, or null when they may stay. */
export function nextStep(me: Me | null, hasSession: boolean): Step | null {
  if (!hasSession) return "/login";
  if (me && me.profile.disclaimer_accepted_at == null) return "/disclaimer";
  if (me && me.wallet == null) return "/start";
  return null;
}

type Ctx = {
  session: Session | null;
  loading: boolean;
  me: Me | null;
  meError: string | null;
  /** The last /me failed offline: `me` is the last good copy, possibly a few minutes old. */
  stale: boolean;
  reload: () => Promise<void>;
};

const SessionContext = createContext<Ctx>({
  session: null,
  loading: true,
  me: null,
  meError: null,
  stale: false,
  reload: async () => {},
});

const ME_KEY = "tp.me.";
const RETRY_MS = 30_000;

/** The last good /me for this user, kept for the tab's life so an offline backend (the Mac
 * sleeps outside market hours) does not lock the learner out of history and sign-out. */
function cachedMe(userId: string | null): Me | null {
  if (!userId) return null;
  try {
    const raw = sessionStorage.getItem(ME_KEY + userId);
    return raw ? (JSON.parse(raw) as Me) : null;
  } catch {
    return null;
  }
}

function cacheMe(me: Me): void {
  try {
    sessionStorage.setItem(ME_KEY + me.profile.id, JSON.stringify(me));
  } catch {
    // Storage full or blocked: the cache is only a fallback.
  }
}

/** Forget every saved account in this tab, so the next person on this device sees none. */
function clearCachedMe(): void {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const key = sessionStorage.key(i);
      if (key?.startsWith(ME_KEY)) sessionStorage.removeItem(key);
    }
  } catch {
    // Storage blocked: nothing was saved.
  }
}

/**
 * Sign out and go to the login page, also when the network is down: try everywhere first,
 * and if that fails, drop the session on this device ('local' needs no network).
 */
export async function signOutHere(go: (url: string) => void): Promise<void> {
  try {
    const { error } = await supabase.auth.signOut();
    if (error) throw error;
  } catch {
    try {
      await supabase.auth.signOut({ scope: "local" });
    } catch {
      // Signed out locally or not, the login page is where to go.
    }
  }
  clearCachedMe();
  go("/login");
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [me, setMe] = useState<Me | null>(null);
  const [meError, setMeError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);

  useEffect(() => {
    let alive = true;
    // getSession() waits for supabase-js to finish reading the URL hash and storage.
    supabase.auth
      .getSession()
      .then(({ data }) => {
        if (!alive) return;
        setSession(data.session);
        setLoading(false);
      })
      .catch(() => {
        if (!alive) return;
        setLoading(false);
      });
    const { data } = supabase.auth.onAuthStateChange((_event, next) => {
      if (!alive) return;
      setSession(next);
      setLoading(false);
    });
    return () => {
      alive = false;
      data.subscription.unsubscribe();
    };
  }, []);

  const token = session?.access_token ?? null;
  const userId = session?.user?.id ?? null;

  const reload = useCallback(async () => {
    if (!token) {
      setMe(null);
      setMeError(null);
      setStale(false);
      return;
    }
    try {
      const fresh = await fetchMe();
      cacheMe(fresh);
      setMe(fresh);
      setMeError(null);
      setStale(false);
    } catch (e) {
      setMeError(e instanceof Error ? e.message : "Could not load your account.");
      if (e instanceof ApiError && e.status === 0) {
        // Offline: keep the copy in memory, else the tab's last good copy for this user.
        const cached = cachedMe(userId);
        setMe((cur) => (cur && cur.profile.id === userId ? cur : cached));
        setStale(true);
      }
    }
  }, [token, userId]);

  useEffect(() => {
    // Loading the account when the session appears or changes.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  // While /me is failing, try again when the exchange answers anything, and every 30 s.
  const failing = token !== null && meError !== null;
  useEffect(() => {
    if (!failing) return;
    const off = connection.subscribe((offline) => {
      if (!offline) void reload();
    });
    const id = setInterval(() => void reload(), RETRY_MS);
    return () => {
      off();
      clearInterval(id);
    };
  }, [failing, reload]);

  const value = useMemo(
    () => ({ session, loading, me: token ? me : null, meError, stale: token ? stale : false, reload }),
    [session, loading, me, meError, stale, reload, token],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): { session: Session | null; loading: boolean } {
  const { session, loading } = useContext(SessionContext);
  return { session, loading };
}

export function useMe(): { me: Me | null; reload: () => Promise<void> } {
  const { me, reload } = useContext(SessionContext);
  return { me, reload };
}

/**
 * Wraps every signed-in page. Sends the visitor to the step they owe (login, disclaimer,
 * start). `here` marks a step page itself: it renders only while that step is the one owed.
 * `admin` also requires the super_admin role.
 */
export function RequireStep({
  children,
  here,
  admin = false,
}: {
  children: ReactNode;
  here?: Step;
  admin?: boolean;
}) {
  const router = useRouter();
  const { session, loading, me, meError, stale, reload } = useContext(SessionContext);

  const ready = !loading && (!session || me !== null);
  const target = ready ? nextStep(me, !!session) : null;
  let redirect: string | null = null;
  if (ready) {
    if (here) {
      if (target !== here) redirect = target ?? "/";
    } else if (target) {
      redirect = target;
    } else if (admin && me?.profile.role !== "super_admin") {
      redirect = "/";
    }
  }

  useEffect(() => {
    if (redirect) router.replace(redirect);
  }, [redirect, router]);

  if (!ready || redirect) {
    if (session && meError && me === null) {
      // No copy of the account to show: keep the nav and offer Sign out right here, since
      // Profile (where Sign out lives) is behind this same gate.
      return (
        <AppShell>
          <main>
            <p role="alert">{meError}</p>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="button" onClick={() => void reload()}>
                Try again
              </button>
              <button type="button" onClick={() => void signOutHere((url) => router.replace(url))}>
                Sign out
              </button>
            </div>
          </main>
        </AppShell>
      );
    }
    return (
      <main style={{ padding: "1rem" }}>
        <p>Loading…</p>
      </main>
    );
  }
  return (
    <>
      {stale && (
        <p role="status" style={{ margin: 0, padding: "0.5rem 1rem", background: "#fff4d6" }}>
          {OFFLINE_COPY}
        </p>
      )}
      {children}
    </>
  );
}
