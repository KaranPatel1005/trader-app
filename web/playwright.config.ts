import { defineConfig, devices } from "@playwright/test";

// End-to-end tests against a mocked world (e2e/fixtures.ts): no real Supabase, no backend, no
// secrets. Every host the app talks to is *.test and is answered inside the browser by routes.
//
// Two dev servers:
// - :3000 has NEXT_PUBLIC_BACKEND_URL=http://backend.test (the normal local setup).
// - :3001 has no NEXT_PUBLIC_BACKEND_URL, so the app reads the backend address from the
//   backend_endpoint row as production does; resilience.spec.ts runs there. Next allows one dev
//   server per build folder, so this one builds into .next/e2e-endpoint (NEXT_DIST_DIR).
// Servers are never reused: one started by hand may point at a real Supabase project.

const SUPABASE = {
  NEXT_PUBLIC_SUPABASE_URL: "http://supabase.test",
  NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: "sb_publishable_test",
};

export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  expect: { timeout: 20_000 },
  workers: 1,
  retries: 0,
  reporter: "list",
  use: {
    ...devices["Desktop Chrome"],
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "app",
      testIgnore: /resilience\.spec\.ts/,
      use: { baseURL: "http://localhost:3000" },
    },
    {
      name: "published-endpoint",
      testMatch: /resilience\.spec\.ts/,
      // This server's CSP names no backend host (production allows the tunnel's
      // *.trycloudflare.com); the fake hosts are *.test, so CSP is bypassed here only.
      use: { baseURL: "http://localhost:3001", bypassCSP: true },
    },
  ],
  webServer: [
    {
      command: "npm run dev -- --port 3000",
      url: "http://localhost:3000/login",
      reuseExistingServer: false,
      timeout: 180_000,
      env: { ...SUPABASE, NEXT_PUBLIC_BACKEND_URL: "http://backend.test" },
    },
    {
      command: "npm run dev -- --port 3001",
      url: "http://localhost:3001/login",
      reuseExistingServer: false,
      timeout: 180_000,
      env: { ...SUPABASE, NEXT_PUBLIC_BACKEND_URL: "", NEXT_DIST_DIR: ".next/e2e-endpoint" },
    },
  ],
});
