import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Order } from "@/lib/types";

const cancelOrder = vi.fn();
const modifyOrder = vi.fn();
vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/api")>()),
  cancelOrder: (...a: unknown[]) => cancelOrder(...a),
  modifyOrder: (...a: unknown[]) => modifyOrder(...a),
}));
let state: unknown;
vi.mock("@/lib/store", () => ({ usePlayground: () => state }));
import OrdersTab from "./OrdersTab";

const mk = (over: Partial<Order>): Order => ({
  id: "o1", symbol: "TCS", side: "BUY", product: "MIS", type: "LIMIT", qty: 5,
  limit_price: 100, trigger_price: null, status: "OPEN", reject_reason: null, square_off: false,
  placed_at: new Date().toISOString(), updated_at: new Date().toISOString(), ...over,
}) as Order;

beforeEach(() => {
  cancelOrder.mockReset().mockResolvedValue({});
  modifyOrder.mockReset().mockResolvedValue({});
  state = { orders: [], fills: {} };
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("OrdersTab", () => {
  it("OPEN LIMIT has Modify and Cancel; FILLED has neither; MARKET open has neither", () => {
    state = { fills: {}, orders: [mk({ id: "a" }), mk({ id: "b", status: "FILLED", symbol: "INFY" }), mk({ id: "c", type: "MARKET", symbol: "SBIN" })] };
    render(<OrdersTab />);
    const rows = screen.getAllByRole("listitem");
    const row = (s: string) => rows.find((r) => within(r).queryByText(s))!;
    expect(within(row("TCS")).getByRole("button", { name: "Modify" })).toBeInTheDocument();
    expect(within(row("TCS")).getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(within(row("INFY")).queryByRole("button")).toBeNull();
    expect(within(row("SBIN")).queryByRole("button")).toBeNull();
  });
  it("cancel asks first and calls cancelOrder on yes", async () => {
    state = { fills: {}, orders: [mk({})] };
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<OrdersTab />);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(confirm).toHaveBeenCalledWith("Cancel this order?");
    expect(cancelOrder).toHaveBeenCalledWith("o1");
  });
  it("cancel does nothing when declined", async () => {
    state = { fills: {}, orders: [mk({})] };
    vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<OrdersTab />);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(cancelOrder).not.toHaveBeenCalled();
  });
  it("modify with price 10.02 shows the tick message and does not call the api", async () => {
    state = { fills: {}, orders: [mk({})] };
    render(<OrdersTab />);
    await userEvent.click(screen.getByRole("button", { name: "Modify" }));
    const price = screen.getByLabelText("Limit price");
    await userEvent.clear(price);
    await userEvent.type(price, "10.02");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText("Price must be a multiple of ₹0.05")).toBeInTheDocument();
    expect(modifyOrder).not.toHaveBeenCalled();
  });
  it("a valid modify calls modifyOrder with the patch", async () => {
    state = { fills: {}, orders: [mk({})] };
    render(<OrdersTab />);
    await userEvent.click(screen.getByRole("button", { name: "Modify" }));
    const price = screen.getByLabelText("Limit price");
    await userEvent.clear(price);
    await userEvent.type(price, "10.05");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(modifyOrder).toHaveBeenCalledWith("o1", { qty: 5, limit_price: 10.05 }));
  });
  it("shows the reject reason", () => {
    state = { fills: {}, orders: [mk({ status: "REJECTED", reject_reason: "Not enough cash" })] };
    render(<OrdersTab />);
    expect(screen.getByText("Not enough cash")).toBeInTheDocument();
  });
  it("shows a catch-up fill note and the square-off label", () => {
    state = {
      orders: [mk({ status: "FILLED", square_off: true })],
      fills: { o1: [{ fill: { id: "f", source: "catch_up" }, note: "Filled while you were away at 101.00" }] },
    };
    render(<OrdersTab />);
    expect(screen.getByText("Filled while you were away at 101.00")).toBeInTheDocument();
    expect(screen.getByText(/Auto square-off 15:10/)).toBeInTheDocument();
  });
});
