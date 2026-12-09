import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FakeSupabase } from "@/test/fakes";

vi.mock("@/lib/env", () => ({
  env: { supabaseUrl: "", supabaseKey: "", backendUrl: null as string | null },
}));
vi.mock("@/lib/supabase", async () => {
  const { fakeSupabase } = await import("@/test/fakes");
  return { supabase: fakeSupabase({ access_token: "tok-1" }) };
});

import { supabase } from "@/lib/supabase";
import {
  ACCOUNT_BLOCKED_REASONS,
  ApiError,
  admin,
  apiFetch,
  connection,
  navigation,
  placeOrder,
  resetApiStateForTests,
  resetWallet,
  savedDay,
} from "./api";
import { resetEndpointForTests } from "./endpoint";

const sb = supabase as unknown as FakeSupabase;
const OFFLINE = "Practice exchange offline. Lessons still work.";

const fetchMock = vi.fn<typeof fetch>();
let go: ReturnType<typeof vi.spyOn>;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function header(call: number, name: string): string | null {
  const init = fetchMock.mock.calls[call][1] as RequestInit;
  return new Headers(init.headers).get(name);
}

async function caught(p: Promise<unknown>): Promise<ApiError> {
  try {
    await p;
  } catch (e) {
    expect(e).toBeInstanceOf(ApiError);
    return e as ApiError;
  }
  throw new Error("expected the call to throw");
}

beforeEach(() => {
  resetEndpointForTests();
  sb.reset({ access_token: "tok-1" }, ["https://api-1.test"]);
  resetApiStateForTests();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  go = vi.spyOn(navigation, "go").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  go.mockRestore();
});

describe("apiFetch", () => {
  it("sends bearer token", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { ok: true }));
    expect(await apiFetch("/me")).toEqual({ ok: true });
    expect(fetchMock.mock.calls[0][0]).toBe("https://api-1.test/me");
    expect(header(0, "Authorization")).toBe("Bearer tok-1");
  });

  it("sends the body as JSON", async () => {
    fetchMock.mockResolvedValueOnce(json(200, {}));
    await apiFetch("/wallet", { method: "POST", body: { amount: 50000 } });
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"amount":50000}');
    expect(header(0, "Content-Type")).toBe("application/json");
  });

  it("network error re-reads endpoint and retries once", async () => {
    sb.reset({ access_token: "tok-1" }, ["https://old.test", "https://new.test"]);
    fetchMock
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(json(201, { id: "o1" }));
    const order = await placeOrder({
      client_order_id: "c-1",
      symbol: "RELIANCE",
      side: "BUY",
      product: "MIS",
      type: "MARKET",
      qty: 1,
    });
    expect(order).toEqual({ id: "o1" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][0]).toBe("https://old.test/orders");
    expect(fetchMock.mock.calls[1][0]).toBe("https://new.test/orders");
    // The retry reuses the same body, so the client_order_id stays the same.
    const first = (fetchMock.mock.calls[0][1] as RequestInit).body;
    const second = (fetchMock.mock.calls[1][1] as RequestInit).body;
    expect(second).toBe(first);
    expect(JSON.parse(String(second)).client_order_id).toBe("c-1");
    expect(connection.offline).toBe(false);
  });

  it("offline after retry fails", async () => {
    const seen: boolean[] = [];
    const unsubscribe = connection.subscribe((offline) => seen.push(offline));
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const e = await caught(apiFetch("/market"));
    expect(e.status).toBe(0);
    expect(e.detail).toBe(OFFLINE);
    expect(e.message).toBe(OFFLINE);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(connection.offline).toBe(true);
    expect(seen).toEqual([true]);

    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(json(200, { open: true }));
    await apiFetch("/market");
    expect(connection.offline).toBe(false);
    expect(seen).toEqual([true, false]);
    unsubscribe();
  });

  it("a 502/503/504 without a JSON body counts as offline and is retried once", async () => {
    fetchMock
      .mockResolvedValueOnce(new Response("<html>Bad gateway</html>", { status: 502 }))
      .mockResolvedValueOnce(new Response("", { status: 504 }));
    const e = await caught(apiFetch("/market"));
    expect(e.status).toBe(0);
    expect(e.detail).toBe(OFFLINE);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(sb.from).toHaveBeenCalledTimes(2);
  });

  it("a 503 with a JSON detail is a refusal, not offline", async () => {
    fetchMock.mockResolvedValueOnce(json(503, { detail: "Exchange is catching up" }));
    const e = await caught(apiFetch("/orders", { method: "POST", body: {} }));
    expect(e.status).toBe(503);
    expect(e.detail).toBe("Exchange is catching up");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(connection.offline).toBe(false);
  });

  it("401 refreshes session once then retries", async () => {
    sb.state.refreshed = { access_token: "tok-2" };
    fetchMock
      .mockResolvedValueOnce(json(401, { detail: "Not signed in" }))
      .mockResolvedValueOnce(json(200, { profile: {} }));
    expect(await apiFetch("/me")).toEqual({ profile: {} });
    expect(sb.auth.refreshSession).toHaveBeenCalledTimes(1);
    expect(header(0, "Authorization")).toBe("Bearer tok-1");
    expect(header(1, "Authorization")).toBe("Bearer tok-2");
    expect(sb.auth.signOut).not.toHaveBeenCalled();
    expect(go).not.toHaveBeenCalled();
  });

  it("concurrent 401s share one refreshSession call", async () => {
    sb.state.refreshed = { access_token: "tok-2" };
    fetchMock.mockImplementation(async (_url, init) => {
      const auth = new Headers((init as RequestInit).headers).get("Authorization");
      return auth === "Bearer tok-2" ? json(200, { ok: true }) : json(401, { detail: "x" });
    });
    const results = await Promise.all([apiFetch("/me"), apiFetch("/market"), apiFetch("/me")]);
    expect(results).toEqual([{ ok: true }, { ok: true }, { ok: true }]);
    expect(sb.auth.refreshSession).toHaveBeenCalledTimes(1);
  });

  it("401 twice signs out", async () => {
    sb.state.refreshed = { access_token: "tok-2" };
    fetchMock.mockImplementation(async () => json(401, { detail: "Not signed in" }));
    const e = await caught(apiFetch("/me"));
    expect(e.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(sb.auth.refreshSession).toHaveBeenCalledTimes(1);
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login");
  });

  it("401 with a failed refresh signs out without retrying", async () => {
    sb.state.refreshed = null;
    fetchMock.mockImplementation(async () => json(401, { detail: "Not signed in" }));
    const e = await caught(apiFetch("/me"));
    expect(e.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login");
  });

  it("403 calls onAccountBlocked with detail and does not retry", async () => {
    fetchMock.mockImplementation(async () => json(403, { detail: "Account disabled" }));
    const e = await caught(apiFetch("/me"));
    expect(e.status).toBe(403);
    expect(e.detail).toBe("Account disabled");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sb.auth.refreshSession).not.toHaveBeenCalled();
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login?reason=Account%20disabled");
  });

  it("an account block clears the local session even when the logout request fails", async () => {
    sb.state.signOutFails = true;
    fetchMock.mockImplementation(async () => json(403, { detail: "Account disabled" }));
    await caught(apiFetch("/me"));
    expect(sb.auth.signOut).toHaveBeenCalledWith({ scope: "local" });
    expect(sb.state.session).toBeNull(); // so /login does not find it and loop
    expect(go).toHaveBeenCalledWith("/login?reason=Account%20disabled");
  });

  it("several 403s together act once", async () => {
    fetchMock.mockImplementation(async () => json(403, { detail: "Account not set up" }));
    const all = await Promise.allSettled([apiFetch("/me"), apiFetch("/market")]);
    expect(all.map((r) => r.status)).toEqual(["rejected", "rejected"]);
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledTimes(1);
  });

  it("refusal detail is passed through", async () => {
    fetchMock.mockResolvedValueOnce(json(409, { detail: "Not enough free cash" }));
    const e = await caught(apiFetch("/orders", { method: "POST", body: {} }));
    expect(e.status).toBe(409);
    expect(e.detail).toBe("Not enough free cash");
    expect(go).not.toHaveBeenCalled();
  });

  it("422 without detail uses the default copy", async () => {
    fetchMock.mockResolvedValueOnce(json(422, {}));
    const e = await caught(apiFetch("/orders", { method: "POST", body: {} }));
    expect(e.status).toBe(422);
    expect(e.detail).toBe("Something was not valid. Check the form.");
  });

  it("path parameters are URL-encoded", async () => {
    fetchMock.mockResolvedValueOnce(json(200, []));
    await savedDay("M&M", "2026-12-08");
    expect(fetchMock.mock.calls[0][0]).toBe("https://api-1.test/days/M%26M/2026-12-08");
  });
  it("a 403 that is not an account block is a plain refusal", async () => {
    fetchMock.mockImplementation(async () => json(403, { detail: "Admins only" }));
    const e = await caught(admin.users());
    expect(e.status).toBe(403);
    expect(e.detail).toBe("Admins only");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sb.auth.refreshSession).not.toHaveBeenCalled();
    expect(sb.auth.signOut).not.toHaveBeenCalled();
    expect(go).not.toHaveBeenCalled();
  });

  it("an 'Account removed' 403 still signs out with the reason", async () => {
    expect(ACCOUNT_BLOCKED_REASONS).toEqual([
      "Account disabled",
      "Account not set up",
      "Account removed",
    ]);
    fetchMock.mockImplementation(async () => json(403, { detail: "Account removed" }));
    const e = await caught(apiFetch("/me"));
    expect(e.detail).toBe("Account removed");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login?reason=Account%20removed");
  });

  it("resetWallet is not re-sent after a network error", async () => {
    sb.reset({ access_token: "tok-1" }, ["https://old.test", "https://new.test"]);
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const e = await caught(resetWallet(100000));
    expect(e.status).toBe(0);
    expect(e.detail).toBe(OFFLINE);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sb.from).toHaveBeenCalledTimes(2); // the address was re-read for the next call
    expect(connection.offline).toBe(true);

    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(json(200, { profile: {} }));
    await apiFetch("/me");
    expect(fetchMock.mock.calls[0][0]).toBe("https://new.test/me");
  });

  it("resetWallet is retried once after a 502 with no JSON body", async () => {
    fetchMock
      .mockResolvedValueOnce(new Response("<html>Bad gateway</html>", { status: 502 }))
      .mockResolvedValueOnce(json(200, { id: "w2", cash: 100000, blocked_cash: 0 }));
    expect(await resetWallet(100000)).toEqual({ id: "w2", cash: 100000, blocked_cash: 0 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect((fetchMock.mock.calls[1][1] as RequestInit).body).toBe('{"amount":100000}');
  });

  it("admin calls that must not run twice are not re-sent after a network error", async () => {
    const calls: Array<() => Promise<unknown>> = [
      () => admin.resetUserWallet("u1", 50000),
      () => admin.createInvite("Asha", "asha@example.test"),
      () => admin.freshLink("i1"),
      () =>
        admin.corporateAction({
          symbol: "TCS",
          kind: "split",
          ratio_num: 2,
          ratio_den: 1,
          ex_date: "2026-12-10",
        }),
    ];
    for (const call of calls) {
      fetchMock.mockReset();
      fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
      const e = await caught(call());
      expect(e.status).toBe(0);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    }
  });
});
