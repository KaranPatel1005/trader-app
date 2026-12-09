import { getBackendUrl, refreshBackendUrl } from "./endpoint";
import { supabase } from "./supabase";
import type {
  AdminUserDetail,
  AdminUserSummary,
  AuditRow,
  Candle,
  CorporateActionRequest,
  FeedStatus,
  Health,
  Invite,
  MarketSnapshot,
  Me,
  Order,
  OrderPatch,
  OrderRequest,
  Outage,
  Preview,
  PreviewRequest,
  Profile,
  Wallet,
} from "./types";

// The browser's only door to the practice exchange. Rules (plan 4, task 3):
// - Every call carries `Authorization: Bearer <access token>`; bodies are JSON.
// - A network failure, or a 502/503/504 with no JSON body (the tunnel, not the backend),
//   re-reads the backend address and retries once with the same body; if that fails too the
//   call throws ApiError(0, OFFLINE) and `connection.offline` becomes true.
// - 401: one shared refreshSession(), then one retry; otherwise sign out and go to /login.
// - 403: the account is blocked. Sign out and go to /login?reason=<detail>; never retried.
// - Anything else throws ApiError(status, detail) with the backend's detail as given.

export const OFFLINE_COPY = "Practice exchange offline. Lessons still work.";
export const INVALID_COPY = "Something was not valid. Check the form.";
const NOT_SIGNED_IN = "Not signed in";

/** 403 details (and WS 4403 reasons) that mean the account itself is blocked. Any other 403,
 * e.g. "Admins only", is a plain refusal. */
export const ACCOUNT_BLOCKED_REASONS: readonly string[] = [
  "Account disabled",
  "Account not set up",
  "Account removed",
];
const FAILED_COPY = "The practice exchange could not answer. Try again.";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

// ---- connection signal ----------------------------------------------------------------

type Listener = (offline: boolean) => void;
const listeners = new Set<Listener>();

/** Whether the practice exchange is unreachable. Subscribers hear every change. */
export const connection: {
  offline: boolean;
  subscribe(fn: Listener): () => void;
} = {
  offline: false,
  subscribe(fn) {
    listeners.add(fn);
    return () => {
      listeners.delete(fn);
    };
  },
};

function setOffline(offline: boolean): void {
  if (connection.offline === offline) return;
  connection.offline = offline;
  for (const fn of [...listeners]) fn(offline);
}

// ---- navigation and session ---------------------------------------------------------

/** Full-page navigation from outside React. Replaceable in tests. */
export const navigation = {
  go(url: string): void {
    window.location.assign(url);
  },
};

let refreshing: Promise<boolean> | null = null;
let leaving = false;

/** One refreshSession() shared by everyone who asks while it is in flight. */
export function refreshSessionOnce(): Promise<boolean> {
  refreshing ??= (async () => {
    try {
      const { data, error } = await supabase.auth.refreshSession();
      return !error && !!data.session;
    } catch {
      return false;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

async function leaveTo(url: string): Promise<void> {
  if (leaving) return; // several failing calls (or the socket) leave once
  leaving = true;
  try {
    // 'local' drops the stored session before any network call, so a failed /logout can
    // never leave it behind (the login page would find it and send us back here, forever).
    await supabase.auth.signOut({ scope: "local" });
  } catch {
    // Signed out locally or not, the login page is where to go.
  }
  navigation.go(url);
}

/** Sign out and go to the login page (the session cannot be refreshed). */
export function signOutToLogin(): Promise<void> {
  return leaveTo("/login");
}

/** The account was disabled or removed: sign out and show the reason on the login page. */
export function onAccountBlocked(detail: string): Promise<void> {
  return leaveTo(detail ? `/login?reason=${encodeURIComponent(detail)}` : "/login");
}

/** Test hook: forget the "already leaving" guard and go back online. */
export function resetApiStateForTests(): void {
  leaving = false;
  refreshing = null;
  setOffline(false);
  listeners.clear();
}

async function accessToken(): Promise<string | null> {
  try {
    const { data } = await supabase.auth.getSession();
    return data.session?.access_token ?? null;
  } catch {
    return null;
  }
}

// ---- fetch ----------------------------------------------------------------------------

type Answer = { status: number; data: unknown; token: string | null };

function parse(text: string): unknown {
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

function detailOf(data: unknown): string | null {
  if (data !== null && typeof data === "object" && "detail" in data) {
    const d = (data as { detail: unknown }).detail;
    if (typeof d === "string" && d) return d;
  }
  return null;
}

/** One attempt, plus the single re-read-and-retry when the exchange cannot be reached. */
async function send(
  path: string,
  method: string,
  body: string | undefined,
  retryOnNetworkError: boolean,
): Promise<Answer> {
  for (let attempt = 0; attempt < 2; attempt++) {
    let reached = false; // fetch was called, so the request may have reached the backend
    try {
      const base = attempt === 0 ? await getBackendUrl() : await refreshBackendUrl();
      const token = await accessToken();
      const headers: Record<string, string> = {};
      if (token) headers.Authorization = `Bearer ${token}`;
      if (body !== undefined) headers["Content-Type"] = "application/json";
      reached = true;
      const res = await fetch(base + path, { method, headers, body, credentials: "omit" });
      const data = parse(await res.text());
      if ([502, 503, 504].includes(res.status) && data === undefined) continue;
      setOffline(false);
      return { status: res.status, data, token };
    } catch {
      // Network failure (TypeError), a body cut short, or no published address: retry once,
      // unless the call is not safe to repeat and may already have reached the backend.
      if (reached && !retryOnNetworkError) {
        if (attempt === 0) await refreshBackendUrl().catch(() => undefined);
        break;
      }
    }
  }
  setOffline(true);
  throw new ApiError(0, OFFLINE_COPY);
}

export async function apiFetch<T>(
  path: string,
  init: { method?: string; body?: unknown; retryOnNetworkError?: boolean } = {},
): Promise<T> {
  // Serialised once: the offline and 401 retries send exactly the same bytes, so an
  // order's client_order_id stays the same and the backend can dedupe it.
  const body = init.body === undefined ? undefined : JSON.stringify(init.body);
  const method = init.method ?? (body === undefined ? "GET" : "POST");
  // False for calls that must not run twice (wallet resets, invites, corporate actions): a
  // network error then fails offline without re-sending. A 502/503/504 with no JSON body
  // still retries: that request never reached the backend.
  const retry = init.retryOnNetworkError ?? true;

  let answer = await send(path, method, body, retry);
  if (answer.status === 401) {
    // If another call already refreshed the session since this one was sent, just retry.
    const current = await accessToken();
    const refreshed = current !== null && current !== answer.token;
    if (!refreshed && !(await refreshSessionOnce())) {
      await signOutToLogin();
      throw new ApiError(401, detailOf(answer.data) ?? NOT_SIGNED_IN);
    }
    answer = await send(path, method, body, retry);
    if (answer.status === 401) {
      await signOutToLogin();
      throw new ApiError(401, detailOf(answer.data) ?? NOT_SIGNED_IN);
    }
  }

  const { status, data } = answer;
  if (status >= 200 && status < 300) return data as T;
  const detail = detailOf(data);
  if (status === 403) {
    if (detail !== null && ACCOUNT_BLOCKED_REASONS.includes(detail)) await onAccountBlocked(detail);
    throw new ApiError(403, detail ?? FAILED_COPY);
  }
  if (detail) throw new ApiError(status, detail);
  throw new ApiError(status, status === 422 ? INVALID_COPY : FAILED_COPY);
}

// ---- typed wrappers --------------------------------------------------------------------

const seg = encodeURIComponent;

export const me = () => apiFetch<Me>("/me");
export const acceptDisclaimer = () => apiFetch<Profile>("/me/disclaimer", { method: "POST" });
export const openWallet = (amount: number) =>
  apiFetch<Wallet>("/wallet", { method: "POST", body: { amount }, retryOnNetworkError: false });
export const resetWallet = (amount: number) =>
  apiFetch<Wallet>("/wallet/reset", {
    method: "POST",
    body: { amount },
    retryOnNetworkError: false,
  });

export const placeOrder = (req: OrderRequest) =>
  apiFetch<Order>("/orders", { method: "POST", body: req });
export const previewOrder = (req: PreviewRequest) =>
  apiFetch<Preview>("/orders/preview", { method: "POST", body: req });
export const modifyOrder = (id: string, patch: OrderPatch) =>
  apiFetch<Order>(`/orders/${seg(id)}`, { method: "PATCH", body: patch });
export const cancelOrder = (id: string) =>
  apiFetch<Order>(`/orders/${seg(id)}`, { method: "DELETE" });

export const market = () => apiFetch<MarketSnapshot>("/market");
export const candles = (symbol: string) =>
  apiFetch<Candle[]>(`/market/${seg(symbol)}/candles`);
export const savedDay = (symbol: string, day: string) =>
  apiFetch<Candle[]>(`/days/${seg(symbol)}/${seg(day)}`);
export const health = () => apiFetch<Health>("/health");

export const admin = {
  users: () => apiFetch<AdminUserSummary[]>("/admin/users"),
  user: (id: string) => apiFetch<AdminUserDetail>(`/admin/users/${seg(id)}`),
  disable: (id: string) =>
    apiFetch<Profile>(`/admin/users/${seg(id)}/disable`, { method: "POST" }),
  enable: (id: string) => apiFetch<Profile>(`/admin/users/${seg(id)}/enable`, { method: "POST" }),
  remove: (id: string) =>
    apiFetch<{ removed: boolean; wallets_removed: number }>(`/admin/users/${seg(id)}`, {
      method: "DELETE",
    }),
  resetUserWallet: (id: string, amount: number) =>
    apiFetch<Wallet>(`/admin/users/${seg(id)}/wallet/reset`, {
      method: "POST",
      body: { amount },
      retryOnNetworkError: false,
    }),
  invites: () => apiFetch<Invite[]>("/admin/invites"),
  createInvite: (name: string, email: string) =>
    apiFetch<{ invite: Invite; link: string }>("/admin/invites", {
      method: "POST",
      body: { name, email },
      retryOnNetworkError: false,
    }),
  freshLink: (id: string) =>
    apiFetch<{ link: string }>(`/admin/invites/${seg(id)}/link`, {
      method: "POST",
      retryOnNetworkError: false,
    }),
  revokeInvite: (id: string) =>
    apiFetch<Invite>(`/admin/invites/${seg(id)}`, { method: "DELETE" }),
  settings: () => apiFetch<Record<string, unknown>>("/admin/settings"),
  putSetting: (key: string, value: unknown) =>
    apiFetch<{ key: string; value: unknown }>(`/admin/settings/${seg(key)}`, {
      method: "PUT",
      body: { value },
    }),
  feed: () => apiFetch<FeedStatus>("/admin/feed"),
  switchFeed: (enabled: boolean) =>
    apiFetch<FeedStatus>("/admin/feed", { method: "POST", body: { enabled } }),
  audit: (limit = 100) => apiFetch<AuditRow[]>(`/admin/audit?limit=${seg(String(limit))}`),
  outages: (limit = 50) => apiFetch<Outage[]>(`/admin/outages?limit=${seg(String(limit))}`),
  corporateAction: (body: CorporateActionRequest) =>
    apiFetch<unknown>("/admin/corporate-actions", {
      method: "POST",
      body,
      retryOnNetworkError: false,
    }),
};
