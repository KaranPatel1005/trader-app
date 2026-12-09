import { describe, expect, it } from "vitest";
import type { Me } from "./types";
import { nextStep } from "./session";

const base: Me = {
  profile: {
    id: "u1",
    name: "A",
    email: "a@x.test",
    role: "learner",
    disabled: false,
    disclaimer_accepted_at: "2026-12-09T00:00:00Z",
  },
  wallet: { id: "w1", cash: 1, blocked_cash: 0 },
  reset_count: 0,
  wallet_limits: { min: 10000, max: 10000000, presets: [50000] },
};

describe("nextStep", () => {
  it("sends a visitor without a session to /login", () => {
    expect(nextStep(null, false)).toBe("/login");
    expect(nextStep(base, false)).toBe("/login");
  });
  it("sends an unaccepted disclaimer to /disclaimer", () => {
    const me = { ...base, profile: { ...base.profile, disclaimer_accepted_at: null } };
    expect(nextStep(me, true)).toBe("/disclaimer");
  });
  it("sends a missing wallet to /start", () => {
    expect(nextStep({ ...base, wallet: null }, true)).toBe("/start");
  });
  it("lets a set-up account through", () => {
    expect(nextStep(base, true)).toBeNull();
  });
});
