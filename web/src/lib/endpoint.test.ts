import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FakeSupabase } from "@/test/fakes";

vi.mock("@/lib/env", () => ({
  env: { supabaseUrl: "", supabaseKey: "", backendUrl: null as string | null },
}));
vi.mock("@/lib/supabase", async () => {
  const { fakeSupabase } = await import("@/test/fakes");
  return { supabase: fakeSupabase({ access_token: "tok-1" }) };
});

import { env } from "@/lib/env";
import { supabase } from "@/lib/supabase";
import { getBackendUrl, refreshBackendUrl, resetEndpointForTests } from "./endpoint";

const sb = supabase as unknown as FakeSupabase;

beforeEach(() => {
  env.backendUrl = null;
  resetEndpointForTests();
  sb.reset({ access_token: "tok-1" }, ["https://api-1.test/", "https://api-2.test"]);
});

describe("endpoint", () => {
  it("the env override wins", async () => {
    env.backendUrl = "http://localhost:8000";
    expect(await getBackendUrl()).toBe("http://localhost:8000");
    expect(await refreshBackendUrl()).toBe("http://localhost:8000");
    expect(sb.from).not.toHaveBeenCalled();
  });

  it("reads the row once and caches it", async () => {
    expect(await getBackendUrl()).toBe("https://api-1.test");
    expect(await getBackendUrl()).toBe("https://api-1.test");
    expect(sb.from).toHaveBeenCalledTimes(1);
    expect(sb.from).toHaveBeenCalledWith("backend_endpoint");
  });

  it("shares one read between concurrent callers", async () => {
    const [a, b] = await Promise.all([getBackendUrl(), getBackendUrl()]);
    expect(a).toBe("https://api-1.test");
    expect(b).toBe("https://api-1.test");
    expect(sb.from).toHaveBeenCalledTimes(1);
  });

  it("refreshBackendUrl reads it again", async () => {
    expect(await getBackendUrl()).toBe("https://api-1.test");
    expect(await refreshBackendUrl()).toBe("https://api-2.test");
    expect(await getBackendUrl()).toBe("https://api-2.test");
    expect(sb.from).toHaveBeenCalledTimes(2);
  });
});
