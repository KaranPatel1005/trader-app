import { describe, expect, it } from "vitest";
import { inr, inrWhole, istDateTime, istTime } from "./format";

describe("format", () => {
  it("runs under a non-IST time zone", () => {
    expect(process.env.TZ).toBe("America/New_York");
    expect(new Date("2026-12-09T03:45:00Z").getHours()).toBe(22);
  });
  it("formats rupees with Indian grouping", () => {
    expect(inr(100000)).toBe("₹1,00,000.00");
    expect(inr(-1240.5)).toBe("-₹1,240.50");
    expect(inrWhole(10000000)).toBe("₹1,00,00,000");
    expect(inrWhole(50000)).toBe("₹50,000");
  });
  it("shows times in IST", () => {
    expect(istTime("2026-12-09T03:45:00Z")).toBe("09:15");
    expect(istDateTime("2026-12-09T09:40:00Z")).toBe("9 Dec, 15:10 IST");
  });
});
