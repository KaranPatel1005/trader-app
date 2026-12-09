import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const h = vi.hoisted(() => ({ feed: vi.fn(), switchFeed: vi.fn() }));
const health = vi.hoisted(() => vi.fn());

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
  return { ApiError, admin: h, health };
});

import FeedPage from "./page";

const FEED = {
  enabled: true,
  provider: "groww",
  last_tick_at: "2026-12-09T09:45:00Z",
  ticks_last_minute: 42,
  requests_last_minute: 10,
  request_limit_per_minute: 60,
  stale_symbols: ["TCS"],
  delayed: false,
  login: { logged_in: true },
  live: { connected: true },
};

beforeEach(() => {
  Object.values(h).forEach((f) => f.mockReset());
  health.mockReset();
  h.feed.mockResolvedValue(FEED);
  health.mockResolvedValue({ calendar_warning: null });
});

describe("feed page", () => {
  it("shows the red warning when the price feed is not logged in", async () => {
    h.feed.mockResolvedValue({ ...FEED, login: { logged_in: false } });
    render(<FeedPage />);
    expect(await screen.findByText("Price feed not logged in")).toBeInTheDocument();
  });

  it("shows the calendar warning from /health", async () => {
    health.mockResolvedValue({ calendar_warning: "Holiday list is out of date" });
    render(<FeedPage />);
    expect(await screen.findByText("Holiday list is out of date")).toBeInTheDocument();
  });

  it("asks to confirm, then switches the feed off", async () => {
    h.switchFeed.mockResolvedValue({ ...FEED, enabled: false });
    render(<FeedPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Turn feed off" }));
    expect(h.switchFeed).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(h.switchFeed).toHaveBeenCalledWith(false));
    expect(await screen.findByRole("button", { name: "Turn feed on" })).toBeInTheDocument();
  });

  it("Back leaves the feed alone", async () => {
    render(<FeedPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Turn feed off" }));
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(h.switchFeed).not.toHaveBeenCalled();
  });

  it("refreshes every 10 s, keeps the last data on failure, and stops on unmount", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { unmount } = render(<FeedPage />);
    await screen.findByText("groww");
    expect(h.feed).toHaveBeenCalledTimes(1);
    h.feed.mockRejectedValueOnce(new Error("boom"));
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.feed).toHaveBeenCalledTimes(2);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("groww")).toBeInTheDocument();
    unmount();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.feed).toHaveBeenCalledTimes(2);
  });
});
