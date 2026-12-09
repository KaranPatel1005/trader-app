import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const select = vi.fn();
const setDraft = vi.fn();
let state: unknown;
vi.mock("@/lib/store", () => ({ usePlayground: () => state }));
let settingsRow: unknown = null;
vi.mock("@/lib/supabase", () => ({
  supabase: {
    from: () => ({ select: () => ({ eq: () => ({ maybeSingle: () => Promise.resolve({ data: settingsRow }) }) }) }),
  },
}));
import PositionsTab from "./PositionsTab";

beforeEach(() => {
  select.mockReset();
  setDraft.mockReset();
  settingsRow = null;
  state = {
    positions: [{ wallet_id: "w", symbol: "TCS", qty: 10, avg_price: 100 }],
    prices: { TCS: { ltp: 112.5, at: null, stale: false } },
    select,
    setDraft,
  };
});
afterEach(cleanup);

describe("PositionsTab", () => {
  it("shows unrealised P&L via inr and Exit pre-fills SELL MIS MARKET", async () => {
    render(<PositionsTab />);
    expect(screen.getByText("+₹125.00")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Exit" }));
    expect(select).toHaveBeenCalledWith("TCS");
    expect(setDraft).toHaveBeenCalledWith({ side: "SELL", product: "MIS", type: "MARKET", qty: 10 });
  });
  it("shows a dash without a price", () => {
    state = { ...(state as object), prices: {} };
    render(<PositionsTab />);
    expect(screen.getByText(/LTP —/)).toBeInTheDocument();
    expect(screen.getByText(/P&L/)).toHaveTextContent("P&L —");
  });
  it("takes the square-off time from settings, falling back to 15:10", async () => {
    render(<PositionsTab />);
    expect(screen.getByText("Intraday positions are squared off automatically at 15:10 IST.")).toBeInTheDocument();
    cleanup();
    settingsRow = { value: { squareoff: "15:20" } };
    render(<PositionsTab />);
    await waitFor(() =>
      expect(screen.getByText("Intraday positions are squared off automatically at 15:20 IST.")).toBeInTheDocument(),
    );
  });
});
