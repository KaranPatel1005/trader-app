import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  session: null as { access_token: string; user: { id: string } } | null,
  me: vi.fn(),
  listeners: new Set<(offline: boolean) => void>(),
  replace: vi.fn(),
  signOut: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: h.replace, push: vi.fn() }) }));
vi.mock("@/lib/supabase", () => ({
  supabase: {
    auth: {
      getSession: vi.fn(async () => ({ data: { session: h.session }, error: null })),
      onAuthStateChange: vi.fn(() => ({ data: { subscription: { unsubscribe: vi.fn() } } })),
      signOut: h.signOut,
    },
  },
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    detail: string;
    constructor(status: number, detail: string) {
      super(detail);
      this.status = status;
      this.detail = detail;
    }
  }
  return {
    ApiError,
    OFFLINE_COPY: "Practice exchange offline. Lessons still work.",
    me: h.me,
    connection: {
      offline: true,
      subscribe(fn: (offline: boolean) => void) {
        h.listeners.add(fn);
        return () => h.listeners.delete(fn);
      },
    },
  };
});

import { ApiError } from "@/lib/api";
import { RequireStep, SessionProvider } from "./session";
import type { Me } from "./types";

const OFFLINE = "Practice exchange offline. Lessons still work.";
const ME: Me = {
  profile: {
    id: "u1",
    name: "Asha",
    email: "a@x.test",
    role: "learner",
    disabled: false,
    disclaimer_accepted_at: "2026-12-09T00:00:00Z",
  },
  wallet: { id: "w1", cash: 100000, blocked_cash: 0 },
  reset_count: 0,
  wallet_limits: { min: 10000, max: 10000000, presets: [50000] },
};

function page() {
  return render(
    <SessionProvider>
      <RequireStep>
        <p>Trade history here</p>
      </RequireStep>
    </SessionProvider>,
  );
}

beforeEach(() => {
  h.session = { access_token: "t", user: { id: "u1" } };
  h.me.mockReset();
  h.listeners.clear();
  h.replace.mockReset();
  h.signOut.mockReset();
  h.signOut.mockResolvedValue({ error: null });
  sessionStorage.clear();
});

describe("RequireStep with the practice exchange offline", () => {
  it("without a saved account, keeps the nav (Profile, Trades) around the offline message", async () => {
    h.me.mockRejectedValue(new ApiError(0, OFFLINE));
    page();
    expect(await screen.findByRole("alert")).toHaveTextContent(OFFLINE);
    expect(screen.getByRole("link", { name: "Profile" })).toHaveAttribute("href", "/profile");
    expect(screen.getByRole("link", { name: "Trades" })).toHaveAttribute("href", "/trades");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("with the last good account in this tab, renders the page plus the offline banner", async () => {
    sessionStorage.setItem("tp.me.u1", JSON.stringify(ME));
    h.me.mockRejectedValue(new ApiError(0, OFFLINE));
    page();
    expect(await screen.findByText("Trade history here")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(OFFLINE);
  });

  it("saves a good answer and reloads /me when the exchange comes back", async () => {
    h.me.mockRejectedValueOnce(new ApiError(0, OFFLINE)).mockResolvedValue(ME);
    page();
    expect(await screen.findByRole("alert")).toHaveTextContent(OFFLINE);
    await act(async () => {
      for (const fn of [...h.listeners]) fn(false);
    });
    expect(await screen.findByText("Trade history here")).toBeInTheDocument();
    expect(screen.queryByText(OFFLINE)).toBeNull();
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem("tp.me.u1") ?? "null")).toEqual(ME));
  });

  it("without a saved account, offers Sign out: drops the session here and goes to login", async () => {
    sessionStorage.setItem("tp.me.other", JSON.stringify(ME));
    // Offline, the everywhere sign-out fails; the local one still clears this device.
    h.signOut.mockImplementation(async (opts?: { scope?: string }) =>
      opts?.scope === "local" ? { error: null } : { error: new Error("Failed to fetch") },
    );
    h.me.mockRejectedValue(new ApiError(0, OFFLINE));
    page();
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(h.replace).toHaveBeenCalledWith("/login"));
    expect(h.signOut).toHaveBeenCalledWith({ scope: "local" });
    expect(sessionStorage.getItem("tp.me.other")).toBeNull();
  });

  it("Sign out still reaches login when supabase throws", async () => {
    h.signOut.mockRejectedValue(new TypeError("Failed to fetch"));
    h.me.mockRejectedValue(new ApiError(0, OFFLINE));
    page();
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(h.replace).toHaveBeenCalledWith("/login"));
  });
});
