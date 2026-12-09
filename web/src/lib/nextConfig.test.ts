import { describe, expect, it } from "vitest";
import nextConfig from "../../next.config";

describe("next.config", () => {
  it("stops `next dev` writing an AGENTS.md of agent-directed text", () => {
    expect(nextConfig.agentRules).toBe(false);
  });
});
