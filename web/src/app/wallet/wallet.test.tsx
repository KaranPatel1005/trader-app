import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  reload: vi.fn(async () => {}),
  resetWallet: vi.fn(),
  market: vi.fn(),
}));

const ME = {
  profile: { id: "u", name: "Asha", email: "a@x.in", role: "student", disabled: false, disclaimer_accepted_at: "t" },
  wallet: { id: "w", start_amount: 100000, cash: 98000, blocked_cash: 3000, free_cash: 95000 },
  reset_count: 2,
  wallet_limits: { min: 10000, max: 10000000, presets: [50000, 100000, 500000, 1000000] },
};

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }) }));
vi.mock("@/lib/session", () => ({
  useMe: () => ({ me: ME, reload: h.reload }),
  RequireStep: ({ children }: { children: React.ReactNode }) => <>{children}</>,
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
  return { ApiError, resetWallet: h.resetWallet, market: h.market };
});

import { ApiError } from "@/lib/api";
import WalletPage from "./page";
import Home from "../page";

beforeEach(() => {
  h.reload.mockClear();
  h.resetWallet.mockReset();
  h.market.mockReset();
  h.market.mockResolvedValue({ open: true, next_open: null, universe: [], delayed: false });
});

describe("wallet reset", () => {
  it("reloads /me on mount so cash and the reset count are current", async () => {
    render(<WalletPage />);
    await waitFor(() => expect(h.reload).toHaveBeenCalledTimes(1));
  });

  it("shows the wallet figures and reset count", () => {
    render(<WalletPage />);
    expect(screen.getByText("₹95,000.00")).toBeInTheDocument();
    expect(screen.getByText(/Reset count/i)).toHaveTextContent("2");
  });

  it("confirm text shows the chosen amount", async () => {
    render(<WalletPage />);
    await userEvent.click(screen.getByRole("button", { name: "₹5,00,000" }));
    expect(
      screen.getByText("Start again with ₹5,00,000? Your old orders and trades are kept in your history."),
    ).toBeInTheDocument();
    expect(h.resetWallet).not.toHaveBeenCalled();
  });

  it("shows a backend refusal inline", async () => {
    h.resetWallet.mockRejectedValue(new ApiError(409, "Close your open orders and positions first"));
    render(<WalletPage />);
    await userEvent.click(screen.getByRole("button", { name: "₹5,00,000" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Close your open orders and positions first")).toBeInTheDocument();
    expect(h.reload).toHaveBeenCalledTimes(1); // the mount reload only
  });

  it("a successful reset calls resetWallet(500000) then me.reload", async () => {
    h.resetWallet.mockResolvedValue({});
    render(<WalletPage />);
    await userEvent.click(screen.getByRole("button", { name: "₹5,00,000" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(h.reload).toHaveBeenCalledTimes(2)); // mount, then after the reset
    expect(h.resetWallet).toHaveBeenCalledWith(500000);
  });

  it("Back leaves the confirm step without resetting", async () => {
    render(<WalletPage />);
    await userEvent.click(screen.getByRole("button", { name: "₹5,00,000" }));
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(h.resetWallet).not.toHaveBeenCalled();
  });
});

describe("home", () => {
  it("reloads /me on mount so the free cash is current", async () => {
    render(<Home />);
    await waitFor(() => expect(h.reload).toHaveBeenCalledTimes(1));
  });

  it("greets, summarises the wallet and links to the playground", async () => {
    render(<Home />);
    expect(screen.getByText(/Asha/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the playground" })).toHaveAttribute("href", "/play");
    expect(screen.getByText("Lessons are on the way.")).toBeInTheDocument();
    await waitFor(() => expect(h.market).toHaveBeenCalled());
    expect(screen.queryByText(/Market closed/)).toBeNull();
  });

  it("shows the closed line when the market is closed", async () => {
    h.market.mockResolvedValue({ open: false, next_open: "2026-12-10T03:45:00Z", universe: [], delayed: false });
    render(<Home />);
    expect(await screen.findByText(/Market closed · opens 10 Dec, 09:15 IST/)).toBeInTheDocument();
  });

  it("shows nothing when the market call fails", async () => {
    h.market.mockRejectedValue(new Error("x"));
    render(<Home />);
    await waitFor(() => expect(h.market).toHaveBeenCalled());
    expect(screen.queryByText(/Market closed/)).toBeNull();
  });
});
