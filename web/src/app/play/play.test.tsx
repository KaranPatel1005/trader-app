import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, waitFor } from "@testing-library/react";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  search: "",
  replace: vi.fn(),
  startTour: vi.fn(),
  maybeStartTour: vi.fn(() => false),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: h.replace, push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(h.search),
}));
vi.mock("@/lib/session", () => ({
  RequireStep: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/store", () => ({
  PlaygroundProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  usePlayground: () => ({ market: null, liveState: "ready", wallet: { id: "w1" } }),
}));
vi.mock("@/lib/tour", () => ({ startTour: h.startTour, maybeStartTour: h.maybeStartTour }));
vi.mock("@/components/AppShell", () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/MarketBanner", () => ({ default: () => null }));
vi.mock("@/components/WalletHeader", () => ({ default: () => null }));
vi.mock("@/components/Watchlist", () => ({ default: () => null }));
vi.mock("@/components/StockPanel", () => ({ default: () => null }));
vi.mock("@/components/OrdersTab", () => ({ default: () => null }));
vi.mock("@/components/PositionsTab", () => ({ default: () => null }));
vi.mock("@/components/HoldingsTab", () => ({ default: () => null }));
vi.mock("driver.js/dist/driver.css", () => ({}));

import PlayPage from "./page";

const slow = { timeout: 3000 };

beforeEach(() => {
  h.search = "";
  h.replace.mockClear();
  h.startTour.mockClear();
  h.maybeStartTour.mockClear();
});

describe("play tour", () => {
  it("Help's replay (?tour=1) starts the tour while already on /play", async () => {
    const view = render(<PlayPage />);
    await waitFor(() => expect(h.maybeStartTour).toHaveBeenCalledTimes(1), slow);
    expect(h.startTour).not.toHaveBeenCalled();

    // Same-route push: Play is not remounted, only the query changes.
    h.search = "tour=1";
    view.rerender(<PlayPage />);
    await waitFor(() => expect(h.startTour).toHaveBeenCalledTimes(1), slow);
    expect(h.replace).toHaveBeenCalledWith("/play");

    // Back to /play: the first-visit tour is not offered again on top of the replay.
    h.search = "";
    view.rerender(<PlayPage />);
    await new Promise((r) => setTimeout(r, 400));
    expect(h.maybeStartTour).toHaveBeenCalledTimes(1);
  });
});
