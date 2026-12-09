import { beforeEach, describe, expect, it } from "vitest";
import { loadWatchlist, saveWatchlist, watchSet } from "./watch";

beforeEach(() => localStorage.clear());

const syms = (n: number, p = "S") => Array.from({ length: n }, (_, i) => `${p}${i}`);

describe("watchSet", () => {
  it("orders selected, positions, holdings, open orders, watchlist, deduplicated", () => {
    expect(
      watchSet({
        selected: "A", positions: ["B", "A"], holdings: ["C"], openOrders: ["B", "D"], watchlist: ["E", "C"],
      }),
    ).toEqual(["A", "B", "C", "D", "E"]);
  });
  it("caps at 50 and always keeps selected", () => {
    const r = watchSet({
      selected: "SEL", positions: syms(30, "P"), holdings: syms(30, "H"), openOrders: [], watchlist: syms(30),
    });
    expect(r).toHaveLength(50);
    expect(r[0]).toBe("SEL");
  });
  it("handles no selection", () => {
    expect(watchSet({ selected: null, positions: [], holdings: [], openOrders: [], watchlist: ["X"] })).toEqual(["X"]);
  });
});

describe("watchlist storage", () => {
  const universe = syms(20);
  it("defaults to the first 10 of the universe", () => {
    expect(loadWatchlist(universe)).toEqual(universe.slice(0, 10));
  });
  it("drops stored symbols missing from the universe", () => {
    saveWatchlist(["S1", "GONE", "S3"]);
    expect(loadWatchlist(universe)).toEqual(["S1", "S3"]);
  });
  it("stores at most 50", () => {
    saveWatchlist(syms(60));
    expect(JSON.parse(localStorage.getItem("tp.watchlist")!)).toHaveLength(50);
  });
  it("falls back to the default on junk", () => {
    localStorage.setItem("tp.watchlist", "{nope");
    expect(loadWatchlist(universe)).toHaveLength(10);
  });
});
