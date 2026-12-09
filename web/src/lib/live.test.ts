import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeSocket, FakeSocketImpl, type FakeSupabase } from "@/test/fakes";

vi.mock("@/lib/env", () => ({
  env: { supabaseUrl: "", supabaseKey: "", backendUrl: null as string | null },
}));
vi.mock("@/lib/supabase", async () => {
  const { fakeSupabase } = await import("@/test/fakes");
  return { supabase: fakeSupabase({ access_token: "tok-1" }) };
});

import { supabase } from "@/lib/supabase";
import { navigation, resetApiStateForTests } from "./api";
import { resetEndpointForTests } from "./endpoint";
import { LiveSocket } from "./live";
import type { LiveEvent } from "./types";

const sb = supabase as unknown as FakeSupabase;

let go: ReturnType<typeof vi.spyOn>;
let events: LiveEvent[];
let states: string[];
let live: LiveSocket;

/** Let pending promises (session and endpoint reads) settle. */
async function flush(): Promise<void> {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await flush();
}

/** Start the socket and bring it to ready. */
async function ready(): Promise<FakeSocket> {
  live.start();
  await flush();
  const s = FakeSocket.last();
  s.emitOpen();
  s.emitMessage({ type: "ready" });
  return s;
}

beforeEach(() => {
  resetEndpointForTests();
  sb.reset({ access_token: "tok-1" }, ["https://api-1.test", "https://api-2.test"]);
  resetApiStateForTests();
  FakeSocket.reset();
  vi.useFakeTimers();
  go = vi.spyOn(navigation, "go").mockImplementation(() => {});
  vi.spyOn(console, "warn").mockImplementation(() => {});
  events = [];
  states = [];
  live = new LiveSocket({
    onEvent: (e) => events.push(e),
    onState: (s) => states.push(s),
    WebSocketImpl: FakeSocketImpl,
  });
});

afterEach(() => {
  live.stop();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("LiveSocket", () => {
  it("sends auth first then watch after ready", async () => {
    live.watch(["RELIANCE", "TCS"]);
    live.start();
    await flush();
    expect(FakeSocket.instances).toHaveLength(1);
    const s = FakeSocket.last();
    expect(s.url).toBe("wss://api-1.test/ws");
    expect(states).toEqual(["connecting"]);
    s.emitOpen();
    expect(s.messages).toEqual([{ type: "auth", token: "tok-1" }]);
    s.emitMessage({ type: "ready" });
    expect(s.messages).toEqual([
      { type: "auth", token: "tok-1" },
      { type: "watch", symbols: ["RELIANCE", "TCS"] },
    ]);
    expect(states).toEqual(["connecting", "ready"]);
  });

  it("watch caps at 50", async () => {
    const s = await ready();
    const symbols = Array.from({ length: 60 }, (_, i) => `S${i}`);
    live.watch(symbols);
    expect(s.messages.at(-1)).toEqual({ type: "watch", symbols: symbols.slice(0, 50) });
  });

  it("4401 refreshes and reconnects without backoff", async () => {
    sb.state.refreshed = { access_token: "tok-2" };
    const s1 = await ready();
    s1.emitClose(4401, "Token expired");
    await flush(); // no timers advanced: the reconnect must not wait
    expect(sb.auth.refreshSession).toHaveBeenCalledTimes(1);
    expect(FakeSocket.instances).toHaveLength(2);
    const s2 = FakeSocket.last();
    s2.emitOpen();
    expect(s2.messages).toEqual([{ type: "auth", token: "tok-2" }]);
    expect(go).not.toHaveBeenCalled();
  });

  it("4401 with a failed refresh signs out to /login", async () => {
    sb.state.refreshed = null;
    const s1 = await ready();
    s1.emitClose(4401, "Not signed in");
    await flush();
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login");
    await advance(60_000);
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("a second 4401 before ready signs out instead of looping", async () => {
    sb.state.refreshed = { access_token: "tok-2" };
    const s1 = await ready();
    s1.emitClose(4401, "Token expired");
    await flush();
    const s2 = FakeSocket.last();
    s2.emitOpen();
    s2.emitClose(4401, "Not signed in");
    await flush();
    expect(sb.auth.refreshSession).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login");
    expect(FakeSocket.instances).toHaveLength(2);
  });

  it("4403 calls onAccountBlocked and stays closed", async () => {
    const s1 = await ready();
    s1.emitClose(4403, "Account disabled");
    await flush();
    expect(sb.auth.signOut).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith("/login?reason=Account%20disabled");
    await advance(60_000);
    expect(FakeSocket.instances).toHaveLength(1);
    expect(sb.auth.refreshSession).not.toHaveBeenCalled();
  });

  it.each([4400, 1008])("%i logs and does not reconnect", async (code) => {
    const s1 = await ready();
    s1.emitClose(code, "Bad message");
    await advance(60_000);
    expect(FakeSocket.instances).toHaveLength(1);
    expect(console.warn).toHaveBeenCalled();
    expect(go).not.toHaveBeenCalled();
  });

  it("abnormal close re-reads endpoint and backs off 1s,2s", async () => {
    const s1 = await ready();
    expect(sb.from).toHaveBeenCalledTimes(1);
    s1.emitClose(1006);
    await advance(999);
    expect(FakeSocket.instances).toHaveLength(1);
    await advance(1);
    expect(FakeSocket.instances).toHaveLength(2);
    expect(sb.from).toHaveBeenCalledTimes(2); // re-read, not the cached address
    expect(FakeSocket.last().url).toBe("wss://api-2.test/ws");
    expect(states).toEqual(["connecting", "ready", "connecting"]);

    FakeSocket.last().emitClose(1006); // the second failed try
    expect(states.at(-1)).toBe("offline");
    await advance(1999);
    expect(FakeSocket.instances).toHaveLength(2);
    await advance(1);
    expect(FakeSocket.instances).toHaveLength(3);

    FakeSocket.last().emitClose(1006);
    await advance(4999);
    expect(FakeSocket.instances).toHaveLength(3);
    await advance(1);
    expect(FakeSocket.instances).toHaveLength(4);
    for (let i = 0; i < 2; i++) {
      FakeSocket.last().emitClose(1006);
      await advance(9999);
      expect(FakeSocket.instances).toHaveLength(4 + i);
      await advance(1);
      expect(FakeSocket.instances).toHaveLength(5 + i);
    }

    // Reaching ready again resets the backoff.
    const s = FakeSocket.last();
    s.emitOpen();
    s.emitMessage({ type: "ready" });
    expect(states.at(-1)).toBe("ready");
    s.emitClose(1006);
    await advance(1000);
    expect(FakeSocket.instances).toHaveLength(7);
  });

  it("does not reconnect after stop and clears its timers", async () => {
    const s1 = await ready();
    s1.emitClose(1006);
    expect(vi.getTimerCount()).toBe(1);
    live.stop();
    expect(vi.getTimerCount()).toBe(0);
    await advance(60_000);
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("stop closes the open socket and ignores its late events", async () => {
    const s1 = await ready();
    live.stop();
    expect(s1.closedWith?.code).toBe(1000);
    s1.emitMessage({ type: "feed", delayed: true });
    s1.emitClose(1006);
    await advance(60_000);
    expect(events).toEqual([]);
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("fill event is normalized", async () => {
    const s = await ready();
    s.emitMessage({
      type: "fill",
      note: "Filled at the first price after the outage",
      fill: {
        id: "f1",
        order_id: "o1",
        user_id: "u1",
        wallet_id: "w1",
        symbol: "RELIANCE",
        side: "BUY",
        product: "MIS",
        qty: 2,
        price: 1250.5,
        ltp: 1250.55,
        at: "2026-12-09T04:00:00+00:00",
        source: "catch_up",
        charges: { brokerage: 0.75, total: 1.2 },
      },
    });
    expect(events).toHaveLength(1);
    const e = events[0];
    expect(e.type).toBe("fill");
    if (e.type !== "fill") return;
    expect(e.note).toBe("Filled at the first price after the outage");
    expect(e.fill).toEqual({
      id: "f1",
      order_id: "o1",
      user_id: "u1",
      wallet_id: "w1",
      symbol: "RELIANCE",
      side: "BUY",
      product: "MIS",
      qty: 2,
      price: 1250.5,
      ltp_at_fill: 1250.55,
      filled_at: "2026-12-09T04:00:00+00:00",
      source: "catch_up",
      charges: { brokerage: 0.75, total: 1.2 },
    });
  });

  it("passes price and feed events through", async () => {
    const s = await ready();
    s.emitMessage({ type: "price", symbol: "TCS", ltp: 3400.05, at: "2026-12-09T04:00:00Z" });
    s.emitMessage({ type: "feed", delayed: true });
    expect(events).toEqual([
      { type: "price", symbol: "TCS", ltp: 3400.05, at: "2026-12-09T04:00:00Z" },
      { type: "feed", delayed: true },
    ]);
  });
});
