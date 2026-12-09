import type { Page } from "@playwright/test";
import { FOOTER, expect, test } from "./fixtures";

// Spec §15, from the invite link to a cancelled order (the lesson step arrives with Plan 5).

async function footerShows(page: Page) {
  await expect(page.getByText(FOOTER, { exact: true })).toBeVisible();
}

test("invite to a placed and cancelled limit order", async ({ page, world }) => {
  const learner = world.addPerson({ email: "asha@example.test", name: "Asha" });
  page.on("dialog", (d) => void d.accept()); // "Cancel this order?"

  // 1. The invite link lands on /welcome with the tokens in the hash.
  await page.goto(`/welcome${world.inviteHash(learner)}`);
  await expect(page.getByRole("heading", { name: "Set your password" })).toBeVisible();
  await footerShows(page);

  // 2. Set the password.
  await page.getByLabel("New password").fill("practice-123");
  await page.getByLabel("Type it again").fill("practice-123");
  await page.getByRole("button", { name: "Save password" }).click();
  await expect(page).toHaveURL(/\/disclaimer$/);
  expect(world.passwords.get(learner.id)).toBe("practice-123");

  // 3. Accept the disclaimer.
  await expect(page.getByRole("heading", { name: "Before you start" })).toBeVisible();
  await footerShows(page);
  await page.getByLabel("I understand this is practice only").check();
  await page.getByRole("button", { name: "Continue" }).click();

  // 4. Choose ₹1,00,000.
  await expect(page).toHaveURL(/\/start$/);
  await expect(page.getByText("Pick the amount you would really trade.")).toBeVisible();
  await footerShows(page);
  await page.getByRole("button", { name: "₹1,00,000", exact: true }).click();

  await expect(page.getByRole("heading", { name: "Hello, Asha" })).toBeVisible();
  await footerShows(page);
  await page.getByRole("link", { name: "Open the playground" }).click();

  // 5. On /play the tour appears; close it.
  await expect(page).toHaveURL(/\/play$/);
  const tour = page.locator(".driver-popover");
  await expect(tour).toBeVisible();
  await expect(tour.getByText("Your watchlist")).toBeVisible();
  await tour.locator(".driver-popover-close-btn").click();
  await expect(tour).toHaveCount(0);
  await footerShows(page);

  // 6. Select TCS, Limit 3905.00, qty 10, and see the estimate.
  await page.getByRole("region", { name: "Watchlist" }).getByRole("button", { name: /^TCS/ }).click();
  const panel = page.getByRole("region", { name: "TCS panel" });
  await expect(panel.getByRole("heading", { name: "TCS ₹3,912.40" })).toBeVisible();
  const form = page.getByRole("form", { name: "Order TCS" });
  await form.getByLabel("Type").selectOption("LIMIT");
  await form.getByLabel("Limit price").fill("3905.00");
  await form.getByLabel("Qty").fill("10");
  await expect(form.getByText(/^Est\. charges ₹/)).toBeVisible();

  // 7. Place it; it shows OPEN in the Orders tab.
  await form.getByRole("button", { name: "Place practice order" }).click();
  await expect(form.getByRole("status")).toHaveText("Order placed");
  await page.getByRole("tab", { name: "Orders" }).click();
  const order = page.getByRole("region", { name: "Orders" }).getByRole("listitem").filter({ hasText: "TCS" });
  await expect(order).toContainText("BUY MIS LIMIT · Qty 10 · Limit ₹3,905.00");
  await expect(order).toContainText(/OPEN · /);

  // 8. Cancel it; it shows CANCELLED.
  await order.getByRole("button", { name: "Cancel" }).click();
  await expect(order).toContainText(/CANCELLED · /);
  await expect(order.getByRole("button", { name: "Cancel" })).toHaveCount(0);

  // 9. The disclaimer footer was checked on every page above (welcome, disclaimer, start, home, play).
  await footerShows(page);
});

test("expired invite link shows the expired message", async ({ page }) => {
  await page.goto(
    "/welcome#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired",
  );
  // Next adds an empty route-announcer alert of its own, so the alert is picked by its text.
  const expired = "This invite link has expired or was already used. Ask the admin for a new one.";
  await expect(page.getByRole("alert").filter({ hasText: expired })).toHaveText(expired);
  await expect(page.getByRole("link", { name: "Go to sign in" })).toBeVisible();
  await expect(page.getByLabel("New password")).toHaveCount(0);
  await footerShows(page);
});
