import { useEffect } from "react";
import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeSocket } from "@/test/fakes";

vi.mock("@/lib/env", () => ({
  env: { supabaseUrl: "", supabaseKey: "", backendUrl: "https://api.test" },
}));

const tables: Record<string, unknown[]> = {};
const ctl: { gate: Promise<void> | null; walletReads: number } = { gate: null, walletReads: 0 };
vi.mock("@/lib/supabase", () => {
  const from = (table: string) => {
    const result = async () => {
      if (table === "wallets") ctl.walletReads += 1;
      else if (ctl.gate) await ctl.gate;
      return { data: tables[table] ?? [], error: null };
    };
    const b: Record<string, unknown> = {};
    b.select = () => b;
    b.eq = () => b;
    b.order = () => b;
    b.limit = () => b;
    b.maybeSingle = async () => {
      const r = await result();
      return { data: (r.data as unknown[])[0] ?? null, error: null };
    };
    b.then = (res: (v: unknown) => unknown) => result().then(res);
    return b;
  };
  return {
    supabase: {
      from,
      auth: { getSession: async () => ({ data: { session: { access_token: "t" } }, error: null }) },
    },
  };
});

const marketMock = vi.fn();
vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("./api")>()),
  market: () => marketMock(),
}));
const reloadMe = vi.fn(async () => {});
vi.mock("@/lib/session", () => ({ useMe: () => ({ me: null, reload: reloadMe }) }));

import { PlaygroundProvider, usePlayground } from "./store";

type Ctx = ReturnType<typeof usePlayground>;
let ctx: Ctx;
function Probe() {
  const value = usePlayground();
  useEffect(() => {
    ctx = value;
  });
  return null;
}

const wallet = { id: "w1", cash: "100000.00", blocked_cash: "0", active: true };
const mkOrder = (status: string, updated_at: string) => ({
  id: "o1", client_order_id: "c1", user_id: "u", wallet_id: "w1", symbol: "TCS", side: "BUY",
  product: "MIS", type: "MARKET", qty: "1", limit_price: null, trigger_price: null, status,
  reject_reason: null, triggered: false, blocked_cash: "0", square_off: false, seq: "1",
  placed_at: "2026-12-09T04:00:00Z", updated_at,
});

const CATCH_UP_NOTE = "Filled while the practice exchange was offline, using minute prices.";
const catchUpRow = {
  id: "f9", order_id: "o1", user_id: "u", wallet_id: "w1", symbol: "TCS", side: "BUY",
  product: "MIS", qty: "1", price: "100.5", ltp_at_fill: "100.5", charges: {}, source: "catch_up",
  filled_at: "2026-12-09T04:05:00Z",
};
const catchUpEvent = {
  id: "f9", order_id: "o1", user_id: "u", wallet_id: "w1", symbol: "TCS", side: "BUY",
  product: "MIS", qty: 1, price: "100.5", ltp: 100.5, charges: {}, source: "catch_up",
  at: "2026-12-09T04:05:00Z",
};

async function mount(): Promise<FakeSocket> {
  render(
    <PlaygroundProvider>
      <Probe />
    </PlaygroundProvider>,
  );
  await waitFor(() => expect(FakeSocket.instances.length).toBe(1));
  const s = FakeSocket.last();
  await act(async () => {
    s.emitOpen();
    s.emitMessage({ type: "ready" });
  });
  await waitFor(() => expect(ctx.wallet?.id).toBe("w1"));
  return s;
}

beforeEach(() => {
  FakeSocket.reset();
  ctl.gate = null;
  ctl.walletReads = 0;
  reloadMe.mockClear();
  vi.stubGlobal("WebSocket", FakeSocket);
  for (const k of Object.keys(tables)) delete tables[k];
  tables.wallets = [wallet];
  tables.orders = [mkOrder("OPEN", "2026-12-09T04:00:00Z")];
  tables.positions = [];
  tables.holdings = [];
  tables.trades = [];
  marketMock.mockResolvedValue({
    open: true,
    next_open: null,
    delayed: false,
    universe: [{ symbol: "TCS", ltp: 100, at: "2026-12-09T04:00:00Z", stale: false }],
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("PlaygroundProvider", () => {
  it("loads rows, converting numeric strings, and the market snapshot", async () => {
    await mount();
    expect(ctx.wallet?.cash).toBe(100000);
    expect(ctx.orders[0].qty).toBe(1);
    expect(ctx.prices.TCS.ltp).toBe(100);
    expect(ctx.market?.open).toBe(true);
    expect(ctx.liveState).toBe("ready");
  });

  it("merges an order event then a fill event", async () => {
    const s = await mount();
    await act(async () => {
      s.emitMessage({ type: "order", order: mkOrder("FILLED", "2026-12-09T04:05:00Z") });
      s.emitMessage({
        type: "fill",
        fill: {
          id: "f1", order_id: "o1", user_id: "u", wallet_id: "w1", symbol: "TCS", side: "BUY",
          product: "MIS", qty: 1, price: "100.5", ltp: 100.5, charges: {}, source: "catch_up",
          at: "2026-12-09T04:05:00Z",
        },
        note: "filled while you were away",
      });
    });
    expect(ctx.orders[0].status).toBe("FILLED");
    expect(ctx.fills.o1[0].fill.price).toBe(100.5);
    expect(ctx.fills.o1[0].note).toBe("filled while you were away");
  });

  it("applies a wallet event", async () => {
    const s = await mount();
    await act(async () => {
      s.emitMessage({ type: "wallet", wallet: { id: "w1", cash: 90000, blocked_cash: 500, free_cash: 89500 } });
    });
    expect(ctx.wallet?.free_cash).toBe(89500);
    expect(ctx.wallet?.blocked_cash).toBe(500);
    expect(reloadMe).toHaveBeenCalled(); // Home, Wallet and Trades read /me
  });

  it("ignores events for another wallet_id", async () => {
    const s = await mount();
    await act(async () => {
      s.emitMessage({ type: "position", wallet_id: "other", symbol: "TCS", qty: 5, avg_price: 1 });
      s.emitMessage({ type: "order", order: { ...mkOrder("FILLED", "2026-12-09T05:00:00Z"), wallet_id: "other" } });
    });
    expect(ctx.positions).toEqual([]);
    expect(ctx.orders[0].status).toBe("OPEN");
  });

  it("reloads on a wallet event with an unknown id", async () => {
    const s = await mount();
    tables.wallets = [{ ...wallet, id: "w2", cash: "50000" }];
    tables.orders = [];
    await act(async () => {
      s.emitMessage({ type: "wallet", wallet: { id: "w2", cash: 50000, blocked_cash: 0, free_cash: 50000 } });
    });
    await waitFor(() => expect(ctx.wallet?.id).toBe("w2"));
    expect(ctx.orders).toEqual([]);
  });

  it("sends the watch set and sets the delayed flag", async () => {
    const s = await mount();
    await waitFor(() => {
      const w = s.messages.filter((m) => (m as { type: string }).type === "watch");
      expect(w.length).toBeGreaterThan(0);
    });
    await act(async () => {
      s.emitMessage({ type: "feed", delayed: true });
    });
    expect(ctx.market?.delayed).toBe(true);
  });

  it("keeps an order event that arrives before the first load commits", async () => {
    let release!: () => void;
    ctl.gate = new Promise<void>((r) => (release = r));
    render(
      <PlaygroundProvider>
        <Probe />
      </PlaygroundProvider>,
    );
    await waitFor(() => expect(FakeSocket.instances.length).toBe(1));
    const s = FakeSocket.last();
    await act(async () => {
      s.emitOpen();
      s.emitMessage({ type: "ready" });
      s.emitMessage({ type: "order", order: mkOrder("FILLED", "2026-12-09T04:05:00Z") });
    });
    await act(async () => release());
    await waitFor(() => expect(ctx.orders[0]?.status).toBe("FILLED"));
  });

  it("reloads after an unknown-wallet event that arrived during a load", async () => {
    let release!: () => void;
    ctl.gate = new Promise<void>((r) => (release = r));
    render(
      <PlaygroundProvider>
        <Probe />
      </PlaygroundProvider>,
    );
    await waitFor(() => expect(FakeSocket.instances.length).toBe(1));
    await waitFor(() => expect(ctl.walletReads).toBe(1)); // read w1, other queries pending
    const s = FakeSocket.last();
    tables.wallets = [{ ...wallet, id: "w2", cash: "50000" }];
    tables.orders = [];
    await act(async () => {
      s.emitOpen();
      s.emitMessage({ type: "ready" });
      s.emitMessage({ type: "wallet", wallet: { id: "w2", cash: 50000, blocked_cash: 0, free_cash: 50000 } });
    });
    await act(async () => release());
    await waitFor(() => expect(ctx.wallet?.id).toBe("w2"));
    expect(ctl.walletReads).toBe(2);
  });

  it("reloads the rows after a reconnect", async () => {
    const s = await mount();
    const before = ctl.walletReads;
    await act(async () => s.emitClose(1006));
    await waitFor(() => expect(FakeSocket.instances.length).toBe(2), { timeout: 3000 });
    await act(async () => {
      const s2 = FakeSocket.last();
      s2.emitOpen();
      s2.emitMessage({ type: "ready" });
    });
    await waitFor(() => expect(ctl.walletReads).toBeGreaterThan(before));
  });

  it("seeds catch-up notes from the fills rows, with the spec's note text", async () => {
    tables.fills = [catchUpRow];
    await mount();
    await waitFor(() => expect(ctx.fills.o1?.length).toBe(1));
    expect(ctx.fills.o1[0].fill.source).toBe("catch_up");
    expect(ctx.fills.o1[0].note).toBe(CATCH_UP_NOTE);
  });

  it("keeps a catch-up note through a reconnect reload", async () => {
    const s = await mount();
    await act(async () => {
      s.emitMessage({ type: "fill", fill: { ...catchUpEvent }, note: "given by the backend" });
    });
    expect(ctx.fills.o1[0].note).toBe("given by the backend");
    const before = ctl.walletReads;
    await act(async () => s.emitClose(1006));
    await waitFor(() => expect(FakeSocket.instances.length).toBe(2), { timeout: 3000 });
    await act(async () => {
      const s2 = FakeSocket.last();
      s2.emitOpen();
      s2.emitMessage({ type: "ready" });
    });
    await waitFor(() => expect(ctl.walletReads).toBeGreaterThan(before));
    await act(async () => {});
    expect(ctx.fills.o1).toHaveLength(1);
    expect(ctx.fills.o1[0].note).toBe("given by the backend");
  });

  it("dedupes and caps the watchlist it sets", async () => {
    await mount();
    await act(async () => ctx.setWatchlist(["A", "A", ...Array.from({ length: 60 }, (_, i) => `S${i}`)]));
    expect(ctx.watchlist).toHaveLength(50);
    expect(new Set(ctx.watchlist).size).toBe(50);
  });
});
