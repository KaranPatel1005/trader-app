import {
  expect,
  test as base,
  type BrowserContext,
  type Route,
  type WebSocketRoute,
} from "@playwright/test";
import type { Invite, Order, Role } from "../src/lib/types";

// A mocked world for the end-to-end tests. Nothing here reaches a network: Supabase
// (http://supabase.test) and the practice exchange (http://backend.test, or the hosts that
// backend_endpoint names) are answered from the in-memory model below, the live socket is a
// routed WebSocket, and any other request leaving localhost is aborted. It is a fake feed with a
// fixed LTP of 3912.40 for TCS.

export const SUPABASE_HOST = "supabase.test";
export const BACKEND = "http://backend.test";
export const FOOTER = "Practice money · education only · not advice";
export const OFFLINE = "Practice exchange offline. Lessons still work.";
export const TCS_LTP = 3912.4;

const UNIVERSE: { symbol: string; ltp: number }[] = [
  { symbol: "INFY", ltp: 1501.25 },
  { symbol: "TCS", ltp: TCS_LTP },
  { symbol: "RELIANCE", ltp: 1250.5 },
];

const LIMITS = { min: 10_000, max: 10_000_000, presets: [50_000, 100_000, 500_000, 1_000_000] };

type Person = {
  id: string;
  email: string;
  name: string;
  role: Role;
  disabled: boolean;
  disclaimer_accepted_at: string | null;
};

type WalletRow = {
  id: string;
  user_id: string;
  start_amount: number;
  cash: number;
  blocked_cash: number;
  active: boolean;
  created_at: string;
  archived_at: string | null;
};

type Socket = { ws: WebSocketRoute; host: string; ready: boolean; userId: string | null };

const nowIso = () => new Date().toISOString();
const round2 = (n: number) => Math.round(n * 100) / 100;
const b64url = (v: unknown) => Buffer.from(JSON.stringify(v)).toString("base64url");

/** An unsigned, JWT-shaped token: supabase-js reads its claims, the mock checks it by value. */
function makeJwt(user: Person): string {
  const iat = Math.floor(Date.now() / 1000);
  return [
    b64url({ alg: "HS256", typ: "JWT" }),
    b64url({
      aud: "authenticated",
      sub: user.id,
      email: user.email,
      role: "authenticated",
      iat,
      exp: iat + 3600,
      session_id: `session-${iat}`,
    }),
    "e2e-unsigned",
  ].join(".");
}

function corsHeaders(route: Route): Record<string, string> {
  const req = route.request().headers();
  return {
    "access-control-allow-origin": req["origin"] ?? "*",
    "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "access-control-allow-headers":
      req["access-control-request-headers"] ?? "authorization, content-type, apikey, x-client-info",
    "access-control-expose-headers": "content-range",
    "access-control-max-age": "600",
  };
}

async function json(route: Route, status: number, body?: unknown): Promise<void> {
  await route.fulfill({
    status,
    headers: { ...corsHeaders(route), "content-type": "application/json" },
    body: body === undefined ? "" : JSON.stringify(body),
  });
}

export class World {
  readonly people = new Map<string, Person>();
  /** access token → user id */
  private readonly tokens = new Map<string, string>();
  /** refresh token → user id */
  private readonly refreshTokens = new Map<string, string>();
  wallet: WalletRow | null = null;
  orders: Order[] = [];
  invites: Invite[] = [];
  private seq = 0;
  private readonly sockets: Socket[] = [];

  /** What backend_endpoint (row id 1) says. */
  endpoint = BACKEND;
  /** Hostnames that refuse connections. */
  readonly down = new Set<string>();
  /** When a refused host is hit, backend_endpoint changes to this (the tunnel moved). */
  moveTo: string | null = null;
  /** Every request answered, as "METHOD url", for assertions and debugging. */
  readonly calls: string[] = [];
  /** Passwords set through updateUser, by user id. */
  readonly passwords = new Map<string, string>();

  addPerson(p: Partial<Person> & { email: string; name: string }): Person {
    const person: Person = {
      id: p.id ?? `00000000-0000-4000-8000-${String(this.people.size + 1).padStart(12, "0")}`,
      role: "learner",
      disabled: false,
      disclaimer_accepted_at: null,
      ...p,
    };
    this.people.set(person.id, person);
    return person;
  }

  openWallet(user: Person, amount: number): WalletRow {
    this.wallet = {
      id: "11111111-1111-4111-8111-111111111111",
      user_id: user.id,
      start_amount: amount,
      cash: amount,
      blocked_cash: 0,
      active: true,
      created_at: nowIso(),
      archived_at: null,
    };
    return this.wallet;
  }

  /** A session for this person, as supabase-js stores it. */
  session(user: Person) {
    const access_token = makeJwt(user);
    const refresh_token = `refresh-${user.id}-${this.tokens.size}`;
    this.tokens.set(access_token, user.id);
    this.refreshTokens.set(refresh_token, user.id);
    const expires_in = 3600;
    return {
      access_token,
      refresh_token,
      token_type: "bearer",
      expires_in,
      expires_at: Math.floor(Date.now() / 1000) + expires_in,
      user: this.authUser(user),
    };
  }

  /** The hash an invite link lands on /welcome with. */
  inviteHash(user: Person): string {
    const s = this.session(user);
    const p = new URLSearchParams({
      access_token: s.access_token,
      expires_in: String(s.expires_in),
      refresh_token: s.refresh_token,
      token_type: "bearer",
      type: "invite",
    });
    return `#${p.toString()}`;
  }

  /** Start signed in: the session is put in localStorage before the first page script runs. */
  async signIn(context: BrowserContext, user: Person, opts: { tourDone?: boolean } = {}) {
    const session = this.session(user);
    await context.addInitScript(
      ({ session, tourDone }) => {
        // Once per tab, so a later sign-out is not undone on the next navigation.
        if (sessionStorage.getItem("e2e.seeded")) return;
        sessionStorage.setItem("e2e.seeded", "1");
        localStorage.setItem("sb-supabase-auth-token", JSON.stringify(session));
        if (tourDone) localStorage.setItem("tp.tour.done", "1");
      },
      { session, tourDone: opts.tourDone ?? true },
    );
  }

  // ---- live socket ----------------------------------------------------------------------

  /** Live sockets that got "ready", optionally only those on one host. */
  readySockets(host?: string): Socket[] {
    return this.sockets.filter((s) => s.ready && (host === undefined || s.host === host));
  }

  broadcast(event: unknown): void {
    const text = JSON.stringify(event);
    for (const s of this.readySockets()) s.ws.send(text);
  }

  /** The admin disabled this person: the backend closes their sockets with 4403. */
  disable(user: Person): void {
    user.disabled = true;
    for (const s of this.readySockets()) {
      if (s.userId === user.id) {
        s.ready = false;
        void s.ws.close({ code: 4403, reason: "Account disabled" });
      }
    }
  }

  /** These hosts stop answering; open sockets on them drop. */
  takeDown(...hosts: string[]): void {
    for (const h of hosts) this.down.add(h);
    for (const s of this.sockets) {
      if (this.down.has(s.host) && s.ready) {
        s.ready = false;
        void s.ws.close({ code: 1011, reason: "Tunnel gone" });
      }
    }
  }

  private refused(host: string): boolean {
    if (!this.down.has(host)) return false;
    if (this.moveTo) {
      this.endpoint = this.moveTo;
      this.moveTo = null;
    }
    return true;
  }

  private onSocket(ws: WebSocketRoute): void {
    const host = new URL(ws.url()).hostname;
    this.calls.push(`WS ${ws.url()}`);
    if (this.refused(host)) {
      void ws.close({ code: 1011, reason: "Unreachable" });
      return;
    }
    const sock: Socket = { ws, host, ready: false, userId: null };
    this.sockets.push(sock);
    ws.onMessage((raw) => {
      let m: { type?: string; token?: string; symbols?: unknown };
      try {
        m = JSON.parse(String(raw));
      } catch {
        void ws.close({ code: 4400, reason: "Bad message" });
        return;
      }
      if (!sock.ready && sock.userId === null) {
        const user = m.type === "auth" && m.token ? this.userFor(m.token) : null;
        if (!user) {
          void ws.close({ code: 4401, reason: "Not signed in" });
          return;
        }
        if (user.disabled) {
          void ws.close({ code: 4403, reason: "Account disabled" });
          return;
        }
        sock.userId = user.id;
        sock.ready = true;
        ws.send(JSON.stringify({ type: "ready" }));
        return;
      }
      if (m.type === "watch" && Array.isArray(m.symbols)) {
        const known = new Map(UNIVERSE.map((q) => [q.symbol, q.ltp]));
        const kept = (m.symbols as string[]).filter((s) => known.has(s));
        ws.send(JSON.stringify({ type: "watching", symbols: kept }));
        for (const s of kept) {
          ws.send(JSON.stringify({ type: "price", symbol: s, ltp: known.get(s), at: nowIso() }));
        }
      }
    });
    ws.onClose(() => {
      sock.ready = false;
    });
  }

  // ---- install ----------------------------------------------------------------------------

  async install(context: BrowserContext): Promise<void> {
    // Registered first, so it runs last: anything not answered below never leaves the machine.
    await context.route(
      (url) => url.hostname !== "localhost" && url.hostname !== "127.0.0.1",
      async (route) => {
        this.calls.push(`BLOCKED ${route.request().method()} ${route.request().url()}`);
        await route.abort("blockedbyclient");
      },
    );
    await context.route(
      (url) => url.hostname.endsWith(".test") && url.hostname !== SUPABASE_HOST,
      (route) => this.backend(route),
    );
    await context.route(
      (url) => url.hostname === SUPABASE_HOST,
      (route) => this.supabase(route),
    );
    await context.routeWebSocket(
      (url) => url.hostname.endsWith(".test"),
      (ws) => this.onSocket(ws),
    );
  }

  // ---- auth -------------------------------------------------------------------------------

  private bearer(route: Route): string | null {
    const h = route.request().headers()["authorization"] ?? "";
    return h.startsWith("Bearer ") ? h.slice(7) : null;
  }

  private userFor(token: string | null): Person | null {
    if (!token) return null;
    const id = this.tokens.get(token);
    return id ? (this.people.get(id) ?? null) : null;
  }

  private authUser(p: Person) {
    return {
      id: p.id,
      aud: "authenticated",
      role: "authenticated",
      email: p.email,
      email_confirmed_at: "2026-12-01T00:00:00Z",
      app_metadata: { provider: "email", providers: ["email"] },
      user_metadata: { name: p.name },
      identities: [],
      created_at: "2026-12-01T00:00:00Z",
      updated_at: nowIso(),
    };
  }

  private async supabase(route: Route): Promise<void> {
    const req = route.request();
    const url = new URL(req.url());
    this.calls.push(`${req.method()} ${req.url()}`);
    if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: corsHeaders(route) });

    if (url.pathname.startsWith("/auth/v1/")) {
      const path = url.pathname.slice("/auth/v1".length);
      if (path === "/user") {
        const user = this.userFor(this.bearer(route));
        if (!user) return json(route, 401, { code: 401, error_code: "bad_jwt", msg: "invalid JWT" });
        if (req.method() === "PUT") {
          const body = req.postDataJSON() as { password?: string };
          if (body.password) this.passwords.set(user.id, body.password);
        }
        return json(route, 200, this.authUser(user));
      }
      if (path === "/token" && url.searchParams.get("grant_type") === "refresh_token") {
        const body = req.postDataJSON() as { refresh_token?: string };
        const id = body.refresh_token ? this.refreshTokens.get(body.refresh_token) : undefined;
        const user = id ? this.people.get(id) : undefined;
        if (!user) {
          return json(route, 400, { code: 400, error_code: "refresh_token_not_found", msg: "Invalid Refresh Token" });
        }
        return json(route, 200, this.session(user));
      }
      if (path === "/logout") return route.fulfill({ status: 204, headers: corsHeaders(route) });
      return json(route, 404, { code: 404, msg: `No mock for ${req.method()} ${path}` });
    }

    if (url.pathname.startsWith("/rest/v1/")) return this.rest(route, url);
    return json(route, 404, { message: "Not found" });
  }

  private tableRows(table: string): Record<string, unknown>[] {
    switch (table) {
      case "backend_endpoint":
        return [{ id: 1, url: this.endpoint, updated_at: nowIso() }];
      case "wallets":
        return this.wallet ? [{ ...this.wallet }] : [];
      case "orders":
        return this.orders.map((o) => ({ ...o }));
      default:
        // positions, holdings, trades, fills, settings: empty in these journeys.
        return [];
    }
  }

  private async rest(route: Route, url: URL): Promise<void> {
    const req = route.request();
    if (req.method() !== "GET") return json(route, 403, { message: "The browser never writes here" });
    const table = url.pathname.slice("/rest/v1/".length);
    let rows = this.tableRows(table);
    // PostgREST filters: only `col=eq.value` is used by the app.
    for (const [key, value] of url.searchParams) {
      if (["select", "order", "limit", "offset"].includes(key)) continue;
      if (value.startsWith("eq.")) {
        const want = value.slice(3);
        rows = rows.filter((r) => String(r[key]) === want);
      }
    }
    const accept = req.headers()["accept"] ?? "";
    if (accept.includes("vnd.pgrst.object")) {
      if (rows.length !== 1) {
        return json(route, 406, {
          code: "PGRST116",
          details: `The result contains ${rows.length} rows`,
          hint: null,
          message: "JSON object requested, multiple (or no) rows returned",
        });
      }
      return json(route, 200, rows[0]);
    }
    return json(route, 200, rows);
  }

  // ---- the practice exchange --------------------------------------------------------------

  private me(user: Person) {
    const w = this.wallet && this.wallet.user_id === user.id ? this.wallet : null;
    return {
      profile: this.profile(user),
      wallet: w && {
        id: w.id,
        start_amount: w.start_amount,
        cash: w.cash,
        blocked_cash: w.blocked_cash,
        free_cash: round2(w.cash - w.blocked_cash),
      },
      reset_count: 0,
      wallet_limits: LIMITS,
    };
  }

  private profile(p: Person) {
    return {
      id: p.id,
      email: p.email,
      name: p.name,
      role: p.role,
      disabled: p.disabled,
      disclaimer_accepted_at: p.disclaimer_accepted_at,
    };
  }

  private walletEvent() {
    const w = this.wallet!;
    return {
      type: "wallet",
      wallet: { id: w.id, cash: w.cash, blocked_cash: w.blocked_cash, free_cash: round2(w.cash - w.blocked_cash) },
    };
  }

  private preview(body: { symbol: string; side: string; type: string; qty: number; limit_price?: number | null }) {
    const ltp = UNIVERSE.find((q) => q.symbol === body.symbol)?.ltp ?? 0;
    const price = body.type === "LIMIT" || body.type === "SL" ? Number(body.limit_price) : ltp;
    const turnover = price * body.qty;
    const charges = round2(turnover * 0.0003 + 15.93);
    return { ok: true, reason: null, charges, needs: body.side === "BUY" ? round2(turnover + charges) : 0 };
  }

  private candles() {
    const ltp = TCS_LTP;
    const end = Math.floor(Date.now() / 60_000) * 60_000;
    return Array.from({ length: 30 }, (_, i) => {
      const o = round2(ltp - 3 + (i % 5));
      return { t: new Date(end - (30 - i) * 60_000).toISOString(), o, h: o + 1.5, l: o - 1.5, c: round2(o + 0.5) };
    });
  }

  private async backend(route: Route): Promise<void> {
    const req = route.request();
    const url = new URL(req.url());
    this.calls.push(`${req.method()} ${req.url()}`);
    if (this.refused(url.hostname)) return route.abort("connectionrefused");
    if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: corsHeaders(route) });

    const user = this.userFor(this.bearer(route));
    if (!user) return json(route, 401, { detail: "Not signed in" });
    if (user.disabled) return json(route, 403, { detail: "Account disabled" });
    const method = req.method();
    const path = url.pathname;
    const body = (method === "POST" || method === "PATCH" ? req.postDataJSON() : null) as Record<string, unknown> | null;

    if (method === "GET" && path === "/me") return json(route, 200, this.me(user));
    if (method === "POST" && path === "/me/disclaimer") {
      user.disclaimer_accepted_at ??= nowIso();
      return json(route, 200, this.profile(user));
    }
    if (method === "POST" && path === "/wallet") {
      const w = this.openWallet(user, Number(body?.amount));
      return json(route, 201, { ...w, free_cash: w.cash });
    }
    if (method === "GET" && path === "/market") {
      return json(route, 200, {
        open: true,
        next_open: null,
        delayed: false,
        universe: UNIVERSE.map((q) => ({ symbol: q.symbol, ltp: q.ltp, at: nowIso(), stale: false })),
      });
    }
    if (method === "GET" && /^\/market\/[^/]+\/candles$/.test(path)) return json(route, 200, this.candles());
    if (method === "POST" && path === "/orders/preview") {
      return json(route, 200, this.preview(body as Parameters<World["preview"]>[0]));
    }
    if (method === "POST" && path === "/orders") return this.placeOrder(route, user, body!);
    const cancel = /^\/orders\/([^/]+)$/.exec(path);
    if (method === "DELETE" && cancel) return this.cancelOrder(route, decodeURIComponent(cancel[1]));

    if (path.startsWith("/admin/")) {
      if (user.role !== "super_admin") return json(route, 403, { detail: "Admins only" });
      if (method === "GET" && path === "/admin/invites") return json(route, 200, this.invites);
      if (method === "POST" && path === "/admin/invites") {
        const invite: Invite = {
          id: `invite-${this.invites.length + 1}`,
          email: String(body?.email),
          name: String(body?.name),
          role: "learner",
          user_id: null,
          created_by: user.id,
          created_at: nowIso(),
          expires_at: new Date(Date.now() + 7 * 86_400_000).toISOString(),
          accepted_at: null,
          revoked: false,
          expired: false,
        };
        this.invites.push(invite);
        const link = `http://${SUPABASE_HOST}/auth/v1/verify?token=e2e-invite-${invite.id}&type=invite&redirect_to=http://localhost:3000/welcome`;
        return json(route, 201, { invite, link });
      }
      if (method === "GET" && path === "/admin/users") return json(route, 200, []);
    }
    return json(route, 404, { detail: "Not Found" });
  }

  private async placeOrder(route: Route, user: Person, body: Record<string, unknown>): Promise<void> {
    const w = this.wallet;
    if (!w) return json(route, 409, { detail: "Open a practice wallet first" });
    const existing = this.orders.find((o) => o.client_order_id === body.client_order_id);
    if (existing) return json(route, 200, existing);
    const p = this.preview(body as Parameters<World["preview"]>[0]);
    const at = nowIso();
    const order: Order = {
      id: `order-${++this.seq}`,
      client_order_id: String(body.client_order_id),
      user_id: user.id,
      wallet_id: w.id,
      symbol: String(body.symbol),
      side: body.side as Order["side"],
      product: body.product as Order["product"],
      type: body.type as Order["type"],
      qty: Number(body.qty),
      limit_price: body.limit_price == null ? null : Number(body.limit_price),
      trigger_price: body.trigger_price == null ? null : Number(body.trigger_price),
      // Only a resting BUY LIMIT below the LTP is used in these journeys: it stays OPEN.
      status: "OPEN",
      reject_reason: null,
      triggered: false,
      blocked_cash: p.needs,
      square_off: false,
      seq: this.seq,
      placed_at: at,
      updated_at: at,
    };
    this.orders.unshift(order);
    w.blocked_cash = round2(w.blocked_cash + order.blocked_cash);
    await json(route, 201, order);
    this.broadcast({ type: "order", order });
    this.broadcast(this.walletEvent());
  }

  private async cancelOrder(route: Route, id: string): Promise<void> {
    const i = this.orders.findIndex((o) => o.id === id);
    if (i < 0) return json(route, 404, { detail: "Order not found" });
    const o = this.orders[i];
    if (o.status !== "OPEN") return json(route, 409, { detail: "Order is not open" });
    const w = this.wallet!;
    w.blocked_cash = round2(w.blocked_cash - o.blocked_cash);
    const cancelled: Order = { ...o, status: "CANCELLED", blocked_cash: 0, seq: ++this.seq, updated_at: nowIso() };
    this.orders[i] = cancelled;
    await json(route, 200, cancelled);
    this.broadcast({ type: "order", order: cancelled });
    this.broadcast(this.walletEvent());
  }
}

/** `world` is installed on the test's browser context before the page opens anything. */
export const test = base.extend<{ world: World }>({
  world: [
    async ({ context }, use) => {
      const world = new World();
      await world.install(context);
      await use(world);
      // Nothing tried to leave the machine.
      expect(world.calls.filter((c) => c.startsWith("BLOCKED"))).toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };
