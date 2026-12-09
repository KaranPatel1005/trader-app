import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  reload: vi.fn(async () => {}),
  rows: [] as Record<string, unknown>[],
  filters: [] as [string, unknown][],
}));

const ME = {
  profile: { id: "u", name: "Asha", email: "a@x.in", role: "learner", disabled: false, disclaimer_accepted_at: "t" },
  wallet: { id: "w2", start_amount: 100000, cash: 100000, blocked_cash: 0, free_cash: 100000 },
  reset_count: 1,
  wallet_limits: { min: 10000, max: 10000000, presets: [100000] },
};

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }) }));
vi.mock("@/lib/session", () => ({
  useMe: () => ({ me: ME, reload: h.reload }),
  RequireStep: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/supabase", () => {
  const b: Record<string, unknown> = {};
  b.select = () => b;
  b.eq = (col: string, v: unknown) => {
    h.filters.push([col, v]);
    return b;
  };
  b.order = () => b;
  b.limit = () => b;
  b.then = (res: (v: unknown) => unknown) =>
    Promise.resolve({
      data: h.rows.filter((r) => h.filters.every(([c, v]) => r[c] === v)),
      error: null,
    }).then(res);
  return { supabase: { from: () => b } };
});

import TradesPage from "./page";

const trade = (id: string, wallet_id: string, symbol: string, net: number, closed_at: string) => ({
  id, user_id: "u", wallet_id, symbol, product: "MIS", qty: "1", buy_price: "100", sell_price: "110",
  buy_charges: "1", sell_charges: "1", gross: "10", net: String(net), sell_fill_id: "f", buy_fill_id: "g",
  opened_at: closed_at, closed_at,
});

beforeEach(() => {
  h.reload.mockClear();
  h.filters = [];
  h.rows = [
    trade("t2", "w2", "TCS", 8, "2026-12-09T05:00:00Z"),
    trade("t1", "w1", "INFY", -50, "2026-12-08T05:00:00Z"),
  ];
});

describe("trades", () => {
  it("reloads /me on mount so an admin reset shows the new wallet", async () => {
    render(<TradesPage />);
    await waitFor(() => expect(h.reload).toHaveBeenCalledTimes(1));
  });

  it("lists trades from earlier wallets too, labelled, with totals for the active wallet only", async () => {
    render(<TradesPage />);
    const infy = await screen.findByRole("link", { name: "INFY" });
    expect(screen.getByRole("link", { name: "TCS" })).toBeInTheDocument();
    const earlierRow = infy.closest("tr") as HTMLElement;
    expect(within(earlierRow).getByText("Earlier wallet")).toBeInTheDocument();
    const activeRow = screen.getByRole("link", { name: "TCS" }).closest("tr") as HTMLElement;
    expect(within(activeRow).queryByText("Earlier wallet")).toBeNull();
    expect(screen.getByText(/Total net/)).toHaveTextContent("Total net ₹8.00 · Total charges ₹2.00");
  });
});
