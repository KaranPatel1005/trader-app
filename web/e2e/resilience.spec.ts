import type { BrowserContext } from "@playwright/test";
import { OFFLINE, expect, test, type World } from "./fixtures";

// Runs on the :3001 server, which has no NEXT_PUBLIC_BACKEND_URL: the app finds the practice
// exchange through the backend_endpoint row, as in production.

const FIRST = "http://first-tunnel.test";
const SECOND = "http://second-tunnel.test";

async function signedInLearner(world: World, context: BrowserContext) {
  const learner = world.addPerson({
    email: "kiran@example.test",
    name: "Kiran",
    disclaimer_accepted_at: "2026-12-01T04:00:00Z",
  });
  world.openWallet(learner, 100_000);
  await world.signIn(context, learner);
  return learner;
}

test("backend address change", async ({ page, context, world }) => {
  await signedInLearner(world, context);
  // The browser reads the first address, but that tunnel is gone and the backend has already
  // published the second one.
  world.endpoint = FIRST;
  world.down.add("first-tunnel.test");
  world.moveTo = SECOND;

  await page.goto("/play");
  await expect(page.getByText("Wallet ₹1,00,000.00")).toBeVisible();
  await expect(page.getByRole("region", { name: "INFY panel" }).getByRole("heading")).toContainText("₹1,501.25");
  await expect.poll(() => world.readySockets("second-tunnel.test").length).toBeGreaterThan(0);

  expect(world.calls).toContain(`GET ${FIRST}/me`);
  expect(world.calls).toContain(`GET ${SECOND}/me`);
  await expect(page.getByText(OFFLINE)).toHaveCount(0);
});

test("offline banner", async ({ page, context, world }) => {
  await signedInLearner(world, context);
  world.endpoint = FIRST;

  await page.goto("/play");
  await expect(page.getByText("Wallet ₹1,00,000.00")).toBeVisible();
  await expect.poll(() => world.readySockets("first-tunnel.test").length).toBeGreaterThan(0);
  await expect(page.getByText(OFFLINE)).toHaveCount(0);

  // The tunnel drops; the address re-read finds a second one, which is down too.
  world.moveTo = SECOND;
  world.takeDown("first-tunnel.test", "second-tunnel.test");

  await expect(page.getByRole("status").filter({ hasText: OFFLINE })).toHaveText(OFFLINE);
  await expect.poll(() => world.calls).toContain(`WS ${SECOND.replace("http", "ws")}/ws`);
});

test("disabled while signed in", async ({ page, context, world }) => {
  const learner = await signedInLearner(world, context);
  world.endpoint = FIRST;

  await page.goto("/play");
  await expect(page.getByText("Wallet ₹1,00,000.00")).toBeVisible();
  await expect.poll(() => world.readySockets().length).toBeGreaterThan(0);

  world.disable(learner);

  await expect(page).toHaveURL(/\/login\?reason=Account(%20|\+)disabled$/);
  await expect(page.getByRole("alert").filter({ hasText: "Account disabled" })).toHaveText("Account disabled");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect(world.calls.some((c) => c.startsWith("POST http://supabase.test/auth/v1/logout"))).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem("sb-supabase-auth-token"))).toBeNull();
});
