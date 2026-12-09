import { FOOTER, expect, test } from "./fixtures";

test("a super_admin creates an invite and sees a copyable link", async ({ page, context, world }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: "http://localhost:3000" });
  const owner = world.addPerson({
    email: "owner@example.test",
    name: "Owner",
    role: "super_admin",
    disclaimer_accepted_at: "2026-12-01T04:00:00Z",
  });
  world.openWallet(owner, 100_000);
  await world.signIn(context, owner);

  await page.goto("/admin/invites");
  await expect(page.getByRole("heading", { name: "Invites" })).toBeVisible();
  await expect(page.getByText("No pending invites.")).toBeVisible();

  await page.getByLabel("Name").fill("Ravi");
  await page.getByLabel("Email").fill("ravi@example.test");
  await page.getByRole("button", { name: "Create invite" }).click();

  const link = page.getByLabel("Invite link");
  await expect(link).toHaveValue(/^http:\/\/supabase\.test\/auth\/v1\/verify\?token=e2e-invite-/);
  await expect(page.getByText("Send this link yourself. It works once and expires in 24 hours.")).toBeVisible();
  await page.getByRole("button", { name: "Copy" }).click();
  await expect(page.getByRole("status")).toHaveText("Copied.");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(await link.inputValue());

  await expect(page.getByRole("listitem").filter({ hasText: "ravi@example.test" })).toContainText("Ravi");
  await expect(page.getByText(FOOTER, { exact: true })).toBeVisible();
});

test("a learner opening /admin lands on /", async ({ page, context, world }) => {
  const learner = world.addPerson({
    email: "learner@example.test",
    name: "Meera",
    disclaimer_accepted_at: "2026-12-01T04:00:00Z",
  });
  world.openWallet(learner, 100_000);
  await world.signIn(context, learner);

  await page.goto("/admin");
  await expect(page).toHaveURL("http://localhost:3000/");
  await expect(page.getByRole("heading", { name: "Hello, Meera" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Admin" })).toHaveCount(0);
  expect(world.calls.filter((c) => c.includes("/admin/"))).toEqual([]);
});
