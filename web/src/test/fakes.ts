import { vi } from "vitest";

/** The only part of a supabase Session the web app reads. */
export type FakeSession = { access_token: string };

/**
 * A WebSocket stand-in: records what the code sends and lets a test emit open, message and
 * close. Every instance is kept in `FakeSocket.instances`, newest last.
 */
export class FakeSocket {
  static instances: FakeSocket[] = [];
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  readonly url: string;
  readyState = 0;
  sent: string[] = [];
  closedWith: { code?: number; reason?: string } | null = null;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeSocket.instances.push(this);
  }

  static reset(): void {
    FakeSocket.instances = [];
  }

  static last(): FakeSocket {
    const s = FakeSocket.instances.at(-1);
    if (!s) throw new Error("no FakeSocket was created");
    return s;
  }

  /** The sent frames, parsed. */
  get messages(): unknown[] {
    return this.sent.map((s) => JSON.parse(s));
  }

  send(data: string): void {
    this.sent.push(data);
  }

  /** Called by the code under test; like the real one it does not fire onclose itself. */
  close(code?: number, reason?: string): void {
    this.readyState = 3;
    this.closedWith = { code, reason };
  }

  emitOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitMessage(data: unknown): void {
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent);
  }

  emitClose(code: number, reason = ""): void {
    this.readyState = 3;
    this.onclose?.({ code, reason, wasClean: code === 1000 } as CloseEvent);
  }
}

/** Use as `WebSocketImpl` in LiveSocket options. */
export const FakeSocketImpl = FakeSocket as unknown as typeof WebSocket;

type FakeState = {
  session: FakeSession | null;
  /** The session refreshSession() gives, or null to make it fail. */
  refreshed: FakeSession | null;
  /** backend_endpoint urls returned by successive reads; the last one repeats. */
  urls: string[];
  urlReads: number;
  /** Make the /logout request fail (network, 5xx, 429): like auth-js, a 'global' or 'others'
   * signOut then keeps the stored session; scope 'local' clears it first. */
  signOutFails: boolean;
};

/**
 * A stand-in for the supabase-js client: auth.getSession / refreshSession / signOut and the
 * `backend_endpoint` read. Mock `@/lib/supabase` with it and call `reset()` in beforeEach.
 */
export function fakeSupabase(session: FakeSession | null) {
  const state: FakeState = {
    session,
    refreshed: null,
    urls: ["https://api-1.test"],
    urlReads: 0,
    signOutFails: false,
  };

  const auth = {
    getSession: vi.fn(async () => ({ data: { session: state.session }, error: null })),
    refreshSession: vi.fn(async () => {
      if (state.refreshed === null) {
        return { data: { session: null, user: null }, error: { message: "refresh failed" } };
      }
      state.session = state.refreshed;
      return { data: { session: state.session, user: null }, error: null };
    }),
    signOut: vi.fn(async (opts?: { scope?: "global" | "local" | "others" }) => {
      const scope = opts?.scope ?? "global";
      if (state.signOutFails && scope !== "local") {
        return { error: { message: "logout request failed" } };
      }
      if (scope !== "others") state.session = null;
      return { error: null };
    }),
  };

  const from = vi.fn((table: string) => {
    const read = async () => {
      if (table !== "backend_endpoint") {
        return { data: null, error: { message: `unexpected table ${table}` } };
      }
      const url = state.urls[Math.min(state.urlReads, state.urls.length - 1)];
      state.urlReads += 1;
      return { data: { url }, error: null };
    };
    const builder = {
      select: () => builder,
      eq: () => builder,
      single: read,
      maybeSingle: read,
    };
    return builder;
  });

  return {
    state,
    auth,
    from,
    /** Back to a fresh fake with this session; clears every spy. */
    reset(next: FakeSession | null, urls: string[] = ["https://api-1.test"]) {
      state.session = next;
      state.refreshed = null;
      state.urls = urls;
      state.urlReads = 0;
      state.signOutFails = false;
      auth.getSession.mockClear();
      auth.refreshSession.mockClear();
      auth.signOut.mockClear();
      from.mockClear();
    },
  };
}

export type FakeSupabase = ReturnType<typeof fakeSupabase>;
