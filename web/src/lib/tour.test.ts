import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const drive = vi.fn();
let config: { onDestroyed?: () => void; steps?: unknown[] } = {};
vi.mock("driver.js", () => ({
  driver: (c: typeof config) => {
    config = c;
    return { drive };
  },
}));

import { TOUR_STEPS, maybeStartTour, startTour } from "./tour";

function addTargets() {
  for (const s of TOUR_STEPS) {
    const el = document.createElement("div");
    el.setAttribute("data-tour", s.element.replace('[data-tour="', "").replace('"]', ""));
    document.body.appendChild(el);
  }
}

beforeEach(() => {
  localStorage.clear();
  drive.mockClear();
  config = {};
});
afterEach(() => {
  document.body.innerHTML = "";
});

describe("tour", () => {
  it("promises only what the stock panel has (no order book in phase 1)", () => {
    const text = TOUR_STEPS.map((s) => s.text).join(" ");
    expect(text).not.toMatch(/order book/i);
    expect(TOUR_STEPS[1].text).toBe(
      "Here you see the chart, the latest price and the order form for the stock you picked.",
    );
  });

  it("has the steps in order, each targeting a data-tour attribute", () => {
    expect(TOUR_STEPS.map((s) => s.element)).toEqual(
      ["watchlist", "stock", "order-form", "order-type", "positions-tab", "wallet-header"].map(
        (n) => `[data-tour="${n}"]`,
      ),
    );
  });

  it("maybeStartTour starts once, then not after the tour ends", () => {
    addTargets();
    expect(maybeStartTour()).toBe(true);
    expect(drive).toHaveBeenCalledTimes(1);
    config.onDestroyed?.();
    expect(localStorage.getItem("tp.tour.done")).toBe("1");
    expect(maybeStartTour()).toBe(false);
    expect(drive).toHaveBeenCalledTimes(1);
  });

  it("startTour always starts, and skips steps whose target is missing", () => {
    localStorage.setItem("tp.tour.done", "1");
    document.body.innerHTML = '<div data-tour="watchlist"></div>';
    startTour();
    expect(drive).toHaveBeenCalledTimes(1);
    expect(config.steps).toHaveLength(1);
  });
});
