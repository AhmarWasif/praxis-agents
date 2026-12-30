import { expect, test, type Page } from "@playwright/test";
import { picture } from "../e2e/helpers";

const enter = async (page: Page) => {
  await page.goto("/");
  await page.waitForURL("**/welcome");
  await picture(page, "hosted-welcome");
  await page.getByRole("button", { name: "Open the demo" }).click();
  await expect(page.getByText("Scripted demo")).toBeVisible();
};
const projects = (page: Page) => page.evaluate(async () => (await (await fetch("/api/projects")).json()).projects);

test("a guest gets from the welcome page to a finished run", async ({ page, context }) => {
  test.setTimeout(150_000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await enter(page);
  const [cookie] = await context.cookies();
  expect(cookie).toMatchObject({ name: "praxis_guest", httpOnly: true, sameSite: "Lax", expires: -1 });
  await expect(page.getByRole("button", { name: "New project" })).toHaveCount(0);
  await expect(page.getByLabel("Claude spending")).toHaveCount(0);

  await page.getByRole("button", { name: "Try the demo" }).click();
  await page.waitForURL(/\/discovery$/);
  await expect(page.getByRole("button", { name: "Upload" })).toHaveCount(0);
  await page.getByRole("button", { name: "Extract requirements" }).click();
  await page.getByRole("button", { name: "Answer" }).click({ timeout: 40_000 });
  await page.getByRole("button", { name: "Use the example answer" }).click();
  await page.getByRole("button", { name: "Save decision" }).click();
  await page.getByRole("button", { name: "Confirm brief" }).click();
  await page.getByRole("link", { name: "Go to Agent Studio" }).click();
  await page.getByRole("button", { name: "Design the workflow" }).click();
  const design = page.getByLabel("Design approval");
  await design.getByRole("checkbox").nth(0).check({ timeout: 40_000 });
  await design.getByRole("checkbox").nth(1).check();
  await design.getByRole("button", { name: "Approve design" }).click();
  await page.getByRole("link", { name: "Go to Execution" }).click();
  await page.getByRole("button", { name: "Start run" }).click();
  const permit = page.getByLabel("Action waiting for approval");
  await permit.getByRole("button", { name: "Approve this one write" }).click({ timeout: 40_000 });
  await expect(permit).toContainText("Post a comment");
  await permit.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByLabel("Workflow output")).toContainText("not_done", { timeout: 40_000 });
  expect(errors).toEqual([]);

  await page.getByRole("button", { name: "Leave demo" }).click();
  await page.waitForURL("**/welcome");
  expect(await context.cookies()).toEqual([]);
});

test("two guests see nothing of each other", async ({ page, browser }) => {
  await enter(page);
  await page.getByRole("button", { name: "Try the demo" }).click();
  await page.waitForURL(/\/discovery$/);
  const theirs = page.url();
  const other = await (await browser.newContext()).newPage();
  await enter(other);
  expect(await projects(page)).toHaveLength(1);
  expect(await projects(other)).toEqual([]);
  await other.goto(theirs);
  await expect(other.getByText("This does not exist.").first()).toBeVisible();
  await expect(other.locator("body")).not.toContainText("Northline Analytics");
  await other.context().close();
});

test("a start that failed does not use up a project", async ({ page }) => {
  await enter(page);
  await page.route("**/documents", (route) => route.fulfill({ status: 503, json: { error: "busy" } }));
  const start = page.getByRole("button", { name: "Try the demo" });
  for (const _ of [1, 2, 3]) {
    await start.click();
    await expect(page.getByText("reading another document", { exact: false })).toBeVisible();
    expect(await projects(page)).toHaveLength(1);
    await page.reload();
  }
  await page.unroute("**/documents");
  await start.click();
  await page.waitForURL(/\/discovery$/);
  await expect(page.locator(".reader")).toContainText("Northline Analytics");
  expect(await projects(page)).toHaveLength(1);
});

test("a guest can also leave on a phone", async ({ page, context }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await enter(page);
  await expect(page.getByRole("button", { name: "Collapse" })).toBeHidden();
  await page.getByRole("button", { name: "Leave demo" }).click();
  await page.waitForURL("**/welcome");
  expect(await context.cookies()).toEqual([]);
});

test("a session that has ended leads back to the welcome page", async ({ page, context }) => {
  await context.addCookies([{ name: "praxis_guest", value: "A".repeat(43), url: "http://127.0.0.1:3140" }]);
  await page.goto("/");
  await page.waitForURL("**/welcome?problem=session_ended");
  await expect(page.getByText("Your session has ended.", { exact: false })).toBeVisible();
});

test("without a session nothing is served, and problems are not free text", async ({ page, request }) => {
  const reply = await request.get("/api/projects");
  expect([reply.status(), await reply.json()]).toEqual([401, { error: "not_signed_in" }]);
  for (const path of ["/auth/demo", "/auth/leave"]) {
    expect((await request.post(path)).status()).toBe(403);
    expect((await request.post(path, { headers: { origin: "http://evil.example" } })).status()).toBe(403);
  }
  for (const headers of [{ host: "localhost:3140" }, { host: "evil.example" }]) {
    expect((await request.get("/welcome", { headers })).status()).toBe(403);
  }
  await page.goto("/welcome?problem=Call%20this%20number");
  await expect(page.locator("body")).not.toContainText("Call this number");
});
