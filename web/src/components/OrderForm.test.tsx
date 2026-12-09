import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { Order } from "@/lib/types";

const placeOrder = vi.fn();
const previewOrder = vi.fn();
vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/api")>()),
  placeOrder: (...a: unknown[]) => placeOrder(...a),
  previewOrder: (...a: unknown[]) => previewOrder(...a),
}));

const setDraft = vi.fn();
let draft: unknown = null;
vi.mock("@/lib/store", () => ({
  usePlayground: () => ({ draft, setDraft }),
}));

import OrderForm from "./OrderForm";

const order = (over: Partial<Order> = {}) => ({ status: "OPEN", reject_reason: null, ...over }) as Order;

// RTL only drains fake timers when it sees a `jest` global; vitest has none (globals off).
(globalThis as unknown as { jest: unknown }).jest = { advanceTimersByTime: vi.advanceTimersByTime };

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

function setup() {
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime, delay: null });
}

beforeEach(() => {
  vi.useFakeTimers();
  placeOrder.mockReset();
  previewOrder.mockReset();
  setDraft.mockReset();
  draft = null;
  previewOrder.mockResolvedValue({ ok: true, reason: null, charges: 18.4, needs: 39068 });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("OrderForm", () => {
  it("preview shows charges and needs", async () => {
    render(<OrderForm symbol="TCS" />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(screen.getByText("Est. charges ₹18.40 · Needs ₹39,068.00")).toBeInTheDocument();
    expect(previewOrder).toHaveBeenCalledTimes(1);
  });

  it("shows the reason of a refused preview", async () => {
    previewOrder.mockResolvedValue({ ok: false, reason: "Not enough cash", charges: 1, needs: 2 });
    render(<OrderForm symbol="TCS" />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(screen.getByText("Not enough cash")).toBeInTheDocument();
  });

  it("double click places once", async () => {
    let resolve!: (o: Order) => void;
    placeOrder.mockReturnValue(new Promise<Order>((r) => (resolve = r)));
    render(<OrderForm symbol="TCS" />);
    const user = setup();
    const btn = screen.getByRole("button", { name: "Place practice order" });
    await user.dblClick(btn);
    expect(placeOrder).toHaveBeenCalledTimes(1);
    await act(async () => resolve(order()));
    expect(screen.getByText("Order placed")).toBeInTheDocument();
  });

  it("retry after error reuses client_order_id, a success then makes a fresh one", async () => {
    placeOrder.mockRejectedValueOnce(new ApiError(0, "offline")).mockResolvedValue(order());
    render(<OrderForm symbol="TCS" />);
    const user = setup();
    const btn = screen.getByRole("button", { name: "Place practice order" });
    await user.click(btn);
    await flush();
    await user.click(btn);
    await flush();
    await user.click(btn);
    await flush();
    expect(placeOrder).toHaveBeenCalledTimes(3);
    const ids = placeOrder.mock.calls.map((c) => (c[0] as { client_order_id: string }).client_order_id);
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).not.toBe(ids[1]);
  });

  it("a symbol switch does not reuse the id or the old outcome", async () => {
    placeOrder.mockRejectedValue(new ApiError(0, "offline"));
    const key = (sym: string) => <OrderForm key={sym} symbol={sym} />;
    const { rerender } = render(key("AAA"));
    const user = setup();
    await user.click(screen.getByRole("button", { name: "Place practice order" }));
    await flush();
    expect(screen.getByText("offline")).toBeInTheDocument();
    rerender(key("BBB"));
    expect(screen.queryByText("offline")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Place practice order" }));
    await flush();
    const [a, b] = placeOrder.mock.calls.map((c) => c[0] as { client_order_id: string; symbol: string });
    expect(b.symbol).toBe("BBB");
    expect(b.client_order_id).not.toBe(a.client_order_id);
  });

  it("refusal detail shown", async () => {
    placeOrder.mockRejectedValue(new ApiError(409, "Market closed"));
    render(<OrderForm symbol="TCS" />);
    const user = setup();
    await user.click(screen.getByRole("button", { name: "Place practice order" }));
    await flush();
    expect(screen.getByText("Market closed")).toBeInTheDocument();
  });

  it("shows a rejected order's reason", async () => {
    placeOrder.mockResolvedValue(order({ status: "REJECTED", reject_reason: "Not enough cash" }));
    render(<OrderForm symbol="TCS" />);
    const user = setup();
    await user.click(screen.getByRole("button", { name: "Place practice order" }));
    await flush();
    expect(screen.getByText("Rejected: Not enough cash")).toBeInTheDocument();
  });

  it("applies a draft and clears it", async () => {
    draft = { side: "SELL", type: "LIMIT", qty: 5, limit: 100.05, product: "CNC" };
    render(<OrderForm symbol="TCS" />);
    expect(setDraft).toHaveBeenCalledWith(null);
    expect(screen.getByLabelText("Qty")).toHaveValue("5");
    expect(screen.getByLabelText("Limit price")).toHaveValue("100.05");
    expect(screen.getByRole("button", { name: "SELL" })).toHaveAttribute("aria-pressed", "true");
  });
});
