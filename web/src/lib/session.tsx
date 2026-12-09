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
import { me as fetchMe } from "./api";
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
  reload: () => Promise<void>;
};

const SessionContext = createContext<Ctx>({
  session: null,
  loading: true,
  me: null,
  meError: null,
  reload: async () => {},
});

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [me, setMe] = useState<Me | null>(null);
  const [meError, setMeError] = useState<string | null>(null);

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

  const reload = useCallback(async () => {
    if (!token) {
      setMe(null);
      setMeError(null);
      return;
    }
    try {
      setMe(await fetchMe());
      setMeError(null);
    } catch (e) {
      setMeError(e instanceof Error ? e.message : "Could not load your account.");
    }
  }, [token]);

  useEffect(() => {
    // Loading the account when the session appears or changes.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  const value = useMemo(
    () => ({ session, loading, me: token ? me : null, meError, reload }),
    [session, loading, me, meError, reload, token],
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
  const { session, loading, me, meError, reload } = useContext(SessionContext);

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
      return (
        <main style={{ padding: "1rem" }}>
          <p role="alert">{meError}</p>
          <button type="button" onClick={() => void reload()}>
            Try again
          </button>
        </main>
      );
    }
    return (
      <main style={{ padding: "1rem" }}>
        <p>Loading…</p>
      </main>
    );
  }
  return <>{children}</>;
}
