import { onAccountBlocked, refreshSessionOnce, signOutToLogin } from "./api";
import { getBackendUrl, refreshBackendUrl } from "./endpoint";
import { supabase } from "./supabase";
import { normalizeEvent, type LiveEvent } from "./types";

// The live connection to WS /ws (protocol: backend/api/ws.py). It authenticates with the
// first message, sends the watch list once the server says "ready", and on close acts by
// code: 4401 refresh the session and reconnect at once; 4403 the account is blocked; 4400 and
// 1008 are bugs, logged and not retried; anything else re-reads the backend address and
// reconnects with backoff.

export type LiveState = "connecting" | "ready" | "offline";

export const MAX_WATCH = 50;
/** Delays before reconnect try 1, 2, 3, 4; then the last one repeats. */
export const BACKOFF_MS = [1000, 2000, 5000, 10000];
/** Failed tries after which the state is "offline". */
const OFFLINE_AFTER = 2;

const CONNECTING = 0;
const OPEN = 1;

function wsUrl(base: string): string {
  return `${base.replace(/^http/i, "ws").replace(/\/+$/, "")}/ws`;
}

export class LiveSocket {
  private readonly onEvent: (e: LiveEvent) => void;
  private readonly onState: (s: LiveState) => void;
  private readonly WS: typeof WebSocket;

  private ws: WebSocket | null = null;
  private symbols: string[] = [];
  private running = false;
  private ready = false;
  private failures = 0;
  /** A 4401 was answered with a refresh and no "ready" has come since. */
  private authRetried = false;
  private timer: ReturnType<typeof setTimeout> | null = null;
  /** Bumped by every connect and by stop, so a stale async step can tell it lost. */
  private generation = 0;

  constructor(opts: {
    onEvent(e: LiveEvent): void;
    onState(s: LiveState): void;
    WebSocketImpl?: typeof WebSocket;
  }) {
    this.onEvent = opts.onEvent;
    this.onState = opts.onState;
    this.WS = opts.WebSocketImpl ?? WebSocket;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.failures = 0;
    this.authRetried = false;
    void this.connect(false);
  }

  /** Replace the watch list (first 50 kept); sent at once when ready, else on ready. */
  watch(symbols: string[]): void {
    this.symbols = symbols.slice(0, MAX_WATCH);
    if (this.ready) this.sendWatch();
  }

  stop(): void {
    this.running = false;
    this.generation++;
    this.clearTimer();
    this.ready = false;
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onclose = null;
      ws.onerror = null;
      if (ws.readyState === CONNECTING || ws.readyState === OPEN) ws.close(1000, "stopped");
    }
  }

  // ---- internals --------------------------------------------------------------------

  private clearTimer(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }

  private sendWatch(): void {
    this.ws?.send(JSON.stringify({ type: "watch", symbols: this.symbols }));
  }

  private async connect(rereadAddress: boolean): Promise<void> {
    const gen = ++this.generation;
    this.clearTimer();
    if (this.failures < OFFLINE_AFTER) this.onState("connecting");
    let base: string;
    let token: string | undefined;
    try {
      base = rereadAddress ? await refreshBackendUrl() : await getBackendUrl();
      token = (await supabase.auth.getSession()).data.session?.access_token;
    } catch {
      if (gen === this.generation && this.running) this.failed();
      return;
    }
    if (gen !== this.generation || !this.running) return;
    if (!token) {
      // No session at all: the same path as a refused token.
      await this.reauth();
      return;
    }

    let ws: WebSocket;
    try {
      ws = new this.WS(wsUrl(base));
    } catch {
      this.failed();
      return;
    }
    this.ws = ws;
    const authToken = token;
    ws.onopen = () => {
      if (this.ws === ws) ws.send(JSON.stringify({ type: "auth", token: authToken }));
    };
    ws.onmessage = (m: MessageEvent) => {
      if (this.ws === ws) this.handleMessage(m.data);
    };
    ws.onclose = (e: CloseEvent) => {
      if (this.ws === ws) void this.handleClose(e.code, e.reason);
    };
  }

  private handleMessage(raw: unknown): void {
    let m: unknown;
    try {
      m = typeof raw === "string" ? JSON.parse(raw) : null;
    } catch {
      return;
    }
    if (m !== null && typeof m === "object" && (m as { type?: unknown }).type === "ready") {
      this.ready = true;
      this.failures = 0;
      this.authRetried = false;
      this.onState("ready");
      this.sendWatch();
      return;
    }
    const event = normalizeEvent(m);
    if (event) this.onEvent(event);
  }

  private async handleClose(code: number, reason: string): Promise<void> {
    this.ws = null;
    this.ready = false;
    if (!this.running) return;
    switch (code) {
      case 4401:
        await this.reauth();
        return;
      case 4403:
        this.running = false;
        this.clearTimer();
        void onAccountBlocked(reason);
        return;
      case 4400:
      case 1008:
        console.warn(`Live connection refused (${code}${reason ? `: ${reason}` : ""})`);
        this.running = false;
        this.clearTimer();
        this.onState("offline");
        return;
      default:
        this.failed();
    }
  }

  /** The token was refused: refresh once and reconnect at once, else sign out. */
  private async reauth(): Promise<void> {
    const gen = this.generation;
    if (this.authRetried) {
      // Refused again straight after a refresh: stop rather than loop.
      this.running = false;
      void signOutToLogin();
      return;
    }
    this.authRetried = true;
    const ok = await refreshSessionOnce();
    if (gen !== this.generation || !this.running) return;
    if (!ok) {
      this.running = false;
      void signOutToLogin();
      return;
    }
    void this.connect(false);
  }

  /** A failed try: re-read the address and reconnect after the next backoff delay. */
  private failed(): void {
    this.failures++;
    this.authRetried = false; // only back-to-back 4401s count as a refresh loop
    if (this.failures === OFFLINE_AFTER) this.onState("offline");
    const delay = BACKOFF_MS[Math.min(this.failures - 1, BACKOFF_MS.length - 1)];
    this.clearTimer();
    this.timer = setTimeout(() => {
      this.timer = null;
      if (this.running) void this.connect(true);
    }, delay);
  }
}
