"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { market as fetchMarket } from "./api";
import { applyBookEvent, upsertOrder } from "./book";
import { LiveSocket, MAX_WATCH, type LiveState } from "./live";
import { useMe } from "./session";
import { supabase } from "./supabase";
import {
  fromRow,
  type Fill,
  type Holding,
  type LiveEvent,
  type MarketSnapshot,
  type Order,
  type Position,
  type Product,
  type OrderType,
  type Side,
  type Trade,
  type Wallet,
} from "./types";
import { loadWatchlist, saveWatchlist, watchSet } from "./watch";
import { CATCH_UP_NOTE } from "./whyFilled";

export type Price = { ltp: number; at: string | null; stale: boolean };
export type MarketState = { open: boolean; next_open: string | null; delayed: boolean };
export type FillNote = { fill: Fill; note?: string };
export type Draft = Partial<{
  side: Side;
  product: Product;
  type: OrderType;
  qty: number;
  limit: number;
  trigger: number;
}>;

export type Playground = {
  wallet: Wallet | null;
  orders: Order[];
  positions: Position[];
  holdings: Holding[];
  trades: Trade[];
  /** Catch-up fills (read with the rows, or seen live), by order id, for notes under orders. */
  fills: Record<string, FillNote[]>;
  prices: Record<string, Price>;
  /** null until the first /market answer arrives. */
  market: MarketState | null;
  liveState: LiveState;
  selected: string | null;
  select(symbol: string | null): void;
  watchlist: string[];
  setWatchlist(list: string[]): void;
  draft: Draft | null;
  setDraft(d: Draft | null): void;
};

const POLL_MS = 30_000;
const LIMIT = 200;

const Ctx = createContext<Playground | null>(null);

export function usePlayground(): Playground {
  const v = useContext(Ctx);
  if (!v) throw new Error("usePlayground must be used inside <PlaygroundProvider>");
  return v;
}

type Rows = {
  wallet: Wallet | null;
  orders: Order[];
  positions: Position[];
  holdings: Holding[];
  trades: Trade[];
  catchUps: Fill[];
};

function rows<T>(data: unknown): T[] {
  return Array.isArray(data) ? data.map((r) => fromRow<T>(r as Record<string, unknown>)) : [];
}

async function loadRows(): Promise<Rows> {
  const w = await supabase.from("wallets").select("*").eq("active", true).maybeSingle();
  if (w.error) throw new Error(w.error.message);
  if (!w.data) return { wallet: null, orders: [], positions: [], holdings: [], trades: [], catchUps: [] };
  const wallet = fromRow<Wallet>(w.data as Record<string, unknown>);
  if (wallet.free_cash === undefined) wallet.free_cash = wallet.cash - wallet.blocked_cash;
  const id = wallet.id;
  const [o, p, h, t, f] = await Promise.all([
    supabase.from("orders").select("*").eq("wallet_id", id).order("placed_at", { ascending: false }).limit(LIMIT),
    supabase.from("positions").select("*").eq("wallet_id", id),
    supabase.from("holdings").select("*").eq("wallet_id", id),
    supabase.from("trades").select("*").eq("wallet_id", id).order("closed_at", { ascending: false }).limit(LIMIT),
    supabase.from("fills").select("*").eq("wallet_id", id).eq("source", "catch_up").order("filled_at", { ascending: false }).limit(LIMIT),
  ]);
  for (const r of [o, p, h, t, f]) if (r.error) throw new Error(r.error.message);
  return {
    wallet,
    orders: rows<Order>(o.data),
    positions: rows<Position>(p.data),
    holdings: rows<Holding>(h.data),
    trades: rows<Trade>(t.data),
    catchUps: rows<Fill>(f.data),
  };
}

/** Notes already held for this wallet, plus the catch-up fills just read; deduped by fill id. */
function mergeCatchUps(
  have: Record<string, FillNote[]>,
  walletId: string | null,
  catchUps: Fill[],
): Record<string, FillNote[]> {
  const next: Record<string, FillNote[]> = {};
  for (const [orderId, list] of Object.entries(have)) {
    const kept = list.filter((x) => x.fill.wallet_id === walletId);
    if (kept.length) next[orderId] = kept;
  }
  for (const fill of catchUps) {
    const list = next[fill.order_id] ?? [];
    if (list.some((x) => x.fill.id === fill.id)) continue;
    next[fill.order_id] = [...list, { fill, note: CATCH_UP_NOTE }];
  }
  return next;
}

export function PlaygroundProvider({ children }: { children: ReactNode }) {
  const { me, reload: reloadMe } = useMe();
  const meWalletId = me?.wallet?.id ?? null;
  // A ref, so a token refresh (a new reload) does not restart the socket.
  const reloadMeRef = useRef(reloadMe);
  useEffect(() => {
    reloadMeRef.current = reloadMe;
  }, [reloadMe]);

  const [wallet, setWallet] = useState<Wallet | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [positions, setPositions] = useState<Position[]>([]);
  const [holdings, setHoldings] = useState<Holding[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [fills, setFills] = useState<Record<string, FillNote[]>>({});
  const [prices, setPrices] = useState<Record<string, Price>>({});
  const [mkt, setMkt] = useState<MarketState | null>(null);
  const [liveState, setLiveState] = useState<LiveState>("connecting");
  const [selectedRaw, setSelected] = useState<string | null>(null);
  const [watchlist, setWatchlistState] = useState<string[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);

  const walletIdRef = useRef<string | null>(null);
  const aliveRef = useRef(true);
  const loadGen = useRef(0);
  const loading = useRef(true); // the first load starts right after mount
  const queue = useRef<LiveEvent[]>([]);
  const everReady = useRef(false);
  const universeRef = useRef<string[]>([]);
  const watchlistReady = useRef(false);
  const socketRef = useRef<LiveSocket | null>(null);

  const applySnapshot = useCallback((snap: MarketSnapshot) => {
    setMkt((m) => ({ open: snap.open, next_open: snap.next_open, delayed: snap.delayed ?? m?.delayed ?? false }));
    universeRef.current = snap.universe.map((q) => q.symbol);
    if (!watchlistReady.current) {
      watchlistReady.current = true;
      setWatchlistState(loadWatchlist(universeRef.current));
    }
    setPrices((prev) => {
      const next = { ...prev };
      for (const q of snap.universe) {
        if (q.ltp === null) continue;
        const cur = next[q.symbol];
        // A live tick newer than the polled quote wins.
        if (cur && q.at && cur.at && Date.parse(cur.at) > Date.parse(q.at)) continue;
        next[q.symbol] = { ltp: q.ltp, at: q.at, stale: q.stale };
      }
      return next;
    });
  }, []);

  // Merge one event into the book. Idempotent, so a queued event that the load already
  // reflects does no harm. A wallet event for an unknown id is handled by the callers.
  const apply = useCallback((e: LiveEvent) => {
    if (!aliveRef.current) return;
    const mine = (id: string) => id === walletIdRef.current;
    switch (e.type) {
      case "price":
        setPrices((p) => ({ ...p, [e.symbol]: { ltp: e.ltp, at: e.at, stale: false } }));
        return;
      case "feed":
        setMkt((m) => (m ? { ...m, delayed: e.delayed } : m));
        return;
      case "wallet":
        if (mine(e.wallet.id)) setWallet((w) => (w ? { ...w, ...e.wallet } : w));
        return;
      case "order":
        if (mine(e.order.wallet_id)) setOrders((l) => upsertOrder(l, e.order));
        return;
      case "fill":
        if (mine(e.fill.wallet_id)) {
          const entry: FillNote = e.note === undefined ? { fill: e.fill } : { fill: e.fill, note: e.note };
          setFills((f) => {
            const have = f[e.fill.order_id] ?? [];
            if (have.some((x) => x.fill.id === e.fill.id)) return f;
            return { ...f, [e.fill.order_id]: [...have, entry] };
          });
        }
        return;
      case "position":
        if (mine(e.wallet_id)) setPositions((l) => applyBookEvent(l, e));
        return;
      case "holding":
        if (mine(e.wallet_id)) setHoldings((l) => applyBookEvent(l, e));
        return;
      case "trade":
        if (mine(e.trade.wallet_id)) {
          setTrades((l) =>
            l.some((t) => t.id === e.trade.id)
              ? l
              : [e.trade, ...l].sort((a, b) => Date.parse(b.closed_at) - Date.parse(a.closed_at)),
          );
        }
        return;
      default:
        return;
    }
  }, []);

  const loadAll = useCallback(async function run(): Promise<void> {
    const gen = ++loadGen.current;
    loading.current = true;
    try {
      const r = await loadRows();
      if (!aliveRef.current || gen !== loadGen.current) return;
      walletIdRef.current = r.wallet?.id ?? null;
      setWallet(r.wallet);
      setOrders(r.orders);
      setPositions(r.positions);
      setHoldings(r.holdings);
      setTrades(r.trades);
      setFills((have) => mergeCatchUps(have, r.wallet?.id ?? null, r.catchUps));
      // Events that arrived while the rows were being read: replay those for this wallet.
      loading.current = false;
      const queued = queue.current.splice(0);
      let reload = false;
      for (const e of queued) {
        if (e.type === "wallet" && e.wallet.id !== walletIdRef.current) reload = true;
        else apply(e);
      }
      if (reload) void run(); // a new wallet (admin reset) that the read may have missed
    } catch (err) {
      if (aliveRef.current) console.warn("Could not load the playground", err);
    } finally {
      if (gen === loadGen.current) {
        loading.current = false;
      }
    }
  }, [apply]);

  const onEvent = useCallback(
    (e: LiveEvent) => {
      if (!aliveRef.current) return;
      const scoped =
        e.type === "order" || e.type === "fill" || e.type === "position" ||
        e.type === "holding" || e.type === "trade" || e.type === "wallet";
      if (scoped && loading.current) {
        queue.current.push(e);
        return;
      }
      // Home, Wallet and Trades show /me's copy of the wallet: keep it current.
      if (e.type === "wallet") void reloadMeRef.current();
      if (e.type === "wallet" && e.wallet.id !== walletIdRef.current) {
        void loadAll(); // a new wallet (admin reset)
        return;
      }
      apply(e);
    },
    [apply, loadAll],
  );

  // Rows: on mount and whenever the account's wallet changes.
  useEffect(() => {
    // Deferred a tick so the effect body itself sets no state.
    void Promise.resolve().then(loadAll);
  }, [loadAll, meWalletId]);

  // Market snapshot and polling.
  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        const snap = await fetchMarket();
        if (!cancelled && aliveRef.current) applySnapshot(snap);
      } catch {
        // The connection banner reports outages; keep the last snapshot.
      }
    };
    void poll();
    const id = setInterval(() => void poll(), POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [applySnapshot]);

  // The live socket, created in an effect only.
  useEffect(() => {
    aliveRef.current = true;
    const sock = new LiveSocket({
      onEvent,
      onState: (st) => {
        if (!aliveRef.current) return;
        setLiveState(st);
        // After a reconnect nothing is replayed: re-read the rows to close the gap.
        if (st === "ready") {
          if (everReady.current) void loadAll();
          everReady.current = true;
        }
      },
    });
    socketRef.current = sock;
    sock.start();
    return () => {
      aliveRef.current = false;
      sock.stop();
      socketRef.current = null;
    };
  }, [onEvent, loadAll]);

  const selected = selectedRaw ?? watchlist[0] ?? null;

  const watching = useMemo(
    () =>
      watchSet({
        selected,
        positions: positions.map((p) => p.symbol),
        holdings: holdings.map((h) => h.symbol),
        openOrders: orders.filter((o) => o.status === "OPEN").map((o) => o.symbol),
        watchlist,
      }),
    [selected, positions, holdings, orders, watchlist],
  );
  const watchKey = watching.join(",");
  useEffect(() => {
    socketRef.current?.watch(watchKey ? watchKey.split(",") : []);
  }, [watchKey]);

  const setWatchlist = useCallback((list: string[]) => {
    const clean = [...new Set(list)].slice(0, MAX_WATCH);
    setWatchlistState(clean);
    saveWatchlist(clean);
  }, []);

  const value = useMemo<Playground>(
    () => ({
      wallet,
      orders,
      positions,
      holdings,
      trades,
      fills,
      prices,
      market: mkt,
      liveState,
      selected,
      select: setSelected,
      watchlist,
      setWatchlist,
      draft,
      setDraft,
    }),
    [wallet, orders, positions, holdings, trades, fills, prices, mkt, liveState, selected, watchlist, setWatchlist, draft],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
