import { expect, test, type Page } from "@playwright/test";
import { AUTH, OWNER } from "./setup";
import { picture } from "../e2e/helpers";

test.describe.configure({ mode: "serial" }); // they share the sign-in server

const next = async (given: object) =>
  (await fetch(`http://127.0.0.1:${AUTH}/test/next`, { method: "POST", body: JSON.stringify(given) })).json();
const signIn = async (page: Page) => {
  await page.goto("/");
  await page.waitForURL("**/welcome");
  await page.getByRole("link", { name: "Owner sign-in with GitHub" }).click();
};

test("the owner signs in, works, and signs out", async ({ page, context }) => {
  await next({ user: OWNER, lifetime: 3600 });
  await signIn(page);
  await expect(page.getByText("Real Claude calls on made-up tickets.")).toBeVisible();
  await expect(page.getByLabel("Claude spending")).toContainText("of $3");
  await expect(page.getByRole("button", { name: "Try the demo" })).toHaveCount(0);
  await picture(page, "hosted-owner");
  for (const cookie of await context.cookies()) {
    expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Lax" });
  }
  expect(await page.evaluate(() => document.cookie + JSON.stringify(localStorage))).not.toContain("eyJ");

  await page.getByRole("button", { name: "New project" }).click();
  await page.getByLabel("Name").fill("Owner only");
  await page.getByLabel("Objective").fill("Something of the owner's.");
  await page.getByRole("button", { name: "Create project" }).click();
  await page.waitForURL(/\/discovery$/);
  const file = (name: string, size: number) => ({ name, mimeType: "text/plain", buffer: Buffer.alloc(size, "a") });
  const picker = page.getByLabel("Upload documents");
  await picker.setInputFiles(file("rules.pdf", 10));
  await expect(page.getByText("PDF and Word files are switched off here", { exact: false })).toBeVisible();
  await picker.setInputFiles(file("rules.txt", 4_000_001));
  await expect(page.getByText("The limit is 4 MB.", { exact: false })).toBeVisible();

  const before = await next({});
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.waitForURL("**/welcome");
  expect((await next({})).signedOut).toBe(before.signedOut + 1);
  expect((await page.request.get("/api/projects")).status()).toBe(401);
});

test("anybody else with a GitHub account is turned away", async ({ page, context }) => {
  await next({ user: "22222222-2222-4222-8222-222222222222", lifetime: 3600 });
  await signIn(page);
  await page.waitForURL("**/welcome?problem=not_the_owner");
  await expect(page.getByText("This account does not own this Praxis.", { exact: false })).toBeVisible();
  expect((await context.cookies()).filter((c) => c.value)).toEqual([]);
});

test("a sign-in that is about to end is renewed", async ({ page }) => {
  await next({ user: OWNER, lifetime: 60 }); // the client renews 90 s before
  await signIn(page);
  await expect(page.getByLabel("Claude spending")).toBeVisible();
  const { refreshed } = await next({ lifetime: 3600 });
  await page.reload();
  await expect(page.getByLabel("Claude spending")).toBeVisible();
  expect((await next({})).refreshed).toBeGreaterThan(refreshed);
});

test("a code that this browser did not ask for is refused", async ({ page }) => {
  await page.goto("/auth/callback?code=stolen");
  await page.waitForURL("**/welcome?problem=sign_in_failed");
  await page.goto("/auth/callback?error=access_denied");
  await page.waitForURL("**/welcome?problem=sign_in_failed");
});
