import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { connection } from "@/lib/api";
import MarketBanner from "./MarketBanner";

afterEach(() => {
  cleanup();
  connection.offline = false;
});

const closed = { open: false, next_open: "2026-12-10T03:45:00Z", delayed: false };

describe("MarketBanner", () => {
  it("offline wins over closed", () => {
    render(<MarketBanner market={closed} liveState="offline" />);
    expect(screen.getByText("Practice exchange offline. Lessons still work.")).toBeInTheDocument();
    expect(screen.queryByText(/Market closed/)).toBeNull();
  });
  it("offline when the api says so", () => {
    connection.offline = true;
    render(<MarketBanner market={closed} liveState="ready" />);
    expect(screen.getByText("Practice exchange offline. Lessons still work.")).toBeInTheDocument();
  });
  it("closed shows the next open in IST with a lesson link", () => {
    render(<MarketBanner market={closed} liveState="ready" />);
    expect(screen.getByText(/Market closed/)).toHaveTextContent("10 Dec, 09:15 IST");
    expect(screen.getByRole("link", { name: "Read a lesson meanwhile" })).toHaveAttribute("href", "/");
  });
  it("delayed shows Prices delayed", () => {
    render(<MarketBanner market={{ open: true, next_open: null, delayed: true }} liveState="ready" />);
    expect(screen.getByText("Prices delayed")).toBeInTheDocument();
  });
  it("shows nothing before market data has loaded", () => {
    const { container } = render(<MarketBanner market={null} liveState="ready" />);
    expect(container).toBeEmptyDOMElement();
  });
  it("offline still shows before market data has loaded", () => {
    render(<MarketBanner market={null} liveState="offline" />);
    expect(screen.getByText("Practice exchange offline. Lessons still work.")).toBeInTheDocument();
  });
  it("shows nothing when all is well", () => {
    const { container } = render(
      <MarketBanner market={{ open: true, next_open: null, delayed: false }} liveState="ready" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
