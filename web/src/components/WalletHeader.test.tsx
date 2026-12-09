import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

let state: unknown;
vi.mock("@/lib/store", () => ({ usePlayground: () => state }));
import WalletHeader from "./WalletHeader";

afterEach(cleanup);

const base = { wallet: { id: "w", cash: 100000, blocked_cash: 0, free_cash: 99000, start_amount: 100000 }, prices: {}, positions: [] };

describe("WalletHeader", () => {
  it("shows a negative Today with the loss style", () => {
    state = {
      ...base,
      trades: [{ id: "t", symbol: "TCS", closed_at: new Date().toISOString(), net: -1240.5 }],
    };
    render(<WalletHeader />);
    const el = screen.getByTestId("today-pnl");
    expect(el).toHaveTextContent("-₹1,240.50");
    expect(el).toHaveStyle({ color: "#c62828" });
    expect(screen.getByText(/Wallet ₹1,00,000.00/)).toBeInTheDocument();
    expect(screen.getByText(/Free ₹99,000.00/)).toBeInTheDocument();
  });
  it("shows a profit with a plus sign in green", () => {
    state = { ...base, trades: [{ id: "t", symbol: "TCS", closed_at: new Date().toISOString(), net: 50 }] };
    render(<WalletHeader />);
    expect(screen.getByTestId("today-pnl")).toHaveTextContent("+₹50.00");
    expect(screen.getByTestId("today-pnl")).toHaveStyle({ color: "#0a7d33" });
  });
});
