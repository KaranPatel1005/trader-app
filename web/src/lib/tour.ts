import { driver } from "driver.js";

export type TourStep = { element: string; title: string; text: string };

const DONE_KEY = "tp.tour.done";

export const TOUR_STEPS: TourStep[] = [
  {
    element: '[data-tour="watchlist"]',
    title: "Your watchlist",
    text: "These are the stocks you are following. Tap one to see its price and chart.",
  },
  {
    element: '[data-tour="stock"]',
    title: "The stock panel",
    text: "Here you see the chart, the latest price and the order form for the stock you picked.",
  },
  {
    element: '[data-tour="order-form"]',
    title: "Placing an order",
    text: "Choose buy or sell, the quantity and a price. It uses practice money only.",
  },
  {
    element: '[data-tour="order-type"]',
    title: "Order type",
    text: "A market order fills at the current price. A limit order waits for the price you set.",
  },
  {
    element: '[data-tour="positions-tab"]',
    title: "Positions",
    text: "Open trades for today show up here, with their running profit or loss.",
  },
  {
    element: '[data-tour="wallet-header"]',
    title: "Your wallet",
    text: "This shows your practice cash, what is free to use, and today's profit or loss.",
  },
];

function isDone(): boolean {
  try {
    return localStorage.getItem(DONE_KEY) !== null;
  } catch {
    return false;
  }
}

function markDone(): void {
  try {
    localStorage.setItem(DONE_KEY, "1");
  } catch {
    // private mode: the tour may show again, which is harmless
  }
}

/** Always starts the tour. Steps whose target is not on the page are left out. */
export function startTour(): void {
  if (typeof document === "undefined") return;
  const steps = TOUR_STEPS.filter((s) => document.querySelector(s.element)).map((s) => ({
    element: s.element,
    popover: { title: s.title, description: s.text },
  }));
  if (steps.length === 0) return;
  driver({
    showProgress: true,
    steps,
    onDestroyed: markDone,
  }).drive();
}

/** Starts the tour only the first time. Returns whether it started. */
export function maybeStartTour(): boolean {
  if (isDone()) return false;
  startTour();
  return true;
}
