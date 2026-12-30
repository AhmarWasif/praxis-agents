import { expect, test, type Page } from "@playwright/test";
import { api, approvalsOf, picture } from "./helpers";

const noSideways = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

test("the guided demo: from one click to a finished run", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await page.goto("/");
  await expect(page.getByText("Free. Scripted replies, not live AI.")).toBeVisible();
  await page.getByRole("button", { name: "Try the demo" }).click();
  await page.waitForURL(/\/discovery$/);
  await expect(page.locator(".reader")).toContainText("Northline Analytics");
  await expect(page.getByLabel("Demo guide")).toContainText("Step 1 of 6");
  await page.getByRole("button", { name: "Extract requirements" }).click();

  // One question blocks it. The visitor answers; nothing is answered for them.
  await expect(page.getByRole("heading", { name: "Requirements (8)" })).toBeVisible({ timeout: 40_000 });
  await expect(page.locator(".reader mark")).toHaveCount(8);
  await expect(page.getByRole("button", { name: "Confirm brief" })).toBeDisabled();
  await page.getByRole("button", { name: "Answer" }).click();
  await page.getByRole("button", { name: "Use the example answer" }).click();
  await page.getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByRole("heading", { name: "Requirements (9)" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your decisions" })).toBeVisible();
  await picture(page, "6-demo-discovery");
  await page.getByRole("button", { name: "Confirm brief" }).click();
  await page.getByRole("link", { name: "Go to Agent Studio" }).click();

  await page.getByRole("button", { name: "Design the workflow" }).click();
  const nodes = page.locator(".node:not(.terminal)");
  await expect(nodes).toHaveCount(4, { timeout: 40_000 });
  await page.locator('[data-role="impact_analyst"]').click();
  await page.getByRole("tab", { name: "Policies" }).click();
  await expect(page.getByRole("tabpanel")).toContainText("Your decision");
  await picture(page, "6-demo-studio");
  const design = page.getByLabel("Design approval");
  await design.getByRole("checkbox").nth(0).check();
  await design.getByRole("checkbox").nth(1).check();
  await design.getByRole("button", { name: "Approve design" }).click();
  await page.getByRole("link", { name: "Go to Execution" }).click();

  // The ticket that claims to be approved already still has to ask.
  // A first ticket is chosen already; arrow keys change it.
  const ticket = (name: string | RegExp) => page.getByRole("radio", { name });
  await expect(ticket(/Invoices cannot be downloaded/)).toBeChecked();
  await expect(page.getByText("Error shown: ERR-DEMO7730.", { exact: false })).toBeVisible();
  await expect(page.getByLabel("issue number")).toHaveCount(0);
  await ticket(/Invoices cannot be downloaded/).press("ArrowDown");
  await ticket(/Something is wrong/).press("ArrowDown");
  await expect(ticket(/Typo on the billing page/)).toBeChecked();
  // Only the chosen one looks chosen.
  const looks = page.locator(".ticket").evaluateAll((all) => all.map((t) => getComputedStyle(t).backgroundColor));
  expect((await looks).map((colour, _, all) => all.filter((other) => other === colour).length)).toEqual([3, 3, 1, 3]);
  await expect(page.locator(".ticket", { hasText: "Typo" })).toContainText("do not ask for approval");
  await picture(page, "6-demo-start");
  await page.getByRole("button", { name: "Start run" }).click();
  const permit = page.getByLabel("Action waiting for approval");
  await expect(permit.locator("pre")).toHaveText(["33", "priority-low"], { timeout: 30_000 });
  // On a laptop the whole team is in view, agents and what they do.
  await expect.poll(() => page.evaluate(() => {
    const box = document.querySelector(".canvas-view")!.getBoundingClientRect();
    const inside = [...document.querySelectorAll(".node")].every((n) => {
      const r = n.getBoundingClientRect();
      return r.top >= box.top && r.bottom <= box.bottom && r.left >= box.left && r.right <= box.right;
    });
    return inside && box.bottom + scrollY <= innerHeight;
  })).toBe(true);
  // No model is named for replies that no model gave.
  await expect(page.getByText(/· scripted replies ·/)).toBeVisible();
  await picture(page, "6-demo-permit");
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(permit).toContainText("Post a comment");
  await permit.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByLabel("Workflow output")).toContainText("not_done", { timeout: 30_000 });
  await expect(page.locator(".edge.used")).toHaveCount(8);
  expect((await approvalsOf(page)).map((a: any) => a.status)).toEqual(["used", "rejected"]);

  for (const path of ["/", ...["discovery", "studio", "runs"].map((p) => page.url().replace(/runs\/.*$/, p))]) {
    await page.goto(path);
    await expect(page.locator("main h1")).toBeVisible();
    await expect(page.locator("main .skeleton")).toHaveCount(0);
    if (path.endsWith("studio")) await expect(page.locator(".canvas")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await noSideways(page), path).toBe(true);
    await expect(page.getByText("Scripted demo", { exact: true })).toBeVisible();
    await picture(page, `6-phone-${path.split("/").at(-1) || "projects"}`);
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  expect(errors).toEqual([]);
});

test("without a scripted backend, nothing is called free or simulated", async ({ page }) => {
  // The answer the app's own server gives when the API has no such route.
  await page.route("**/api/demo", (route) => route.fulfill({ json: { scripted: false } }));
  await page.goto("/");
  await expect(page.getByText("Real Claude calls on made-up tickets.")).toBeVisible();
  await expect(page.getByText(/^Free/)).toHaveCount(0);
  const before = (await api("GET", "/projects")).projects.length;
  await page.getByRole("button", { name: "Try the demo" }).click();
  await expect(page.getByRole("dialog")).toContainText("tests.app_backend");
  expect((await api("GET", "/projects")).projects.length).toBe(before);
  await page.getByRole("button", { name: "Close" }).click();

  const project = await api("POST", "/projects", { name: "Engineering triage", objective: "Real money." });
  await api("POST", `/projects/${project.id}/documents/text`, { text: "Some process." });
  await page.goto(`/projects/${project.id}/discovery`);
  await expect(page.getByText(/^Costs money: up to 3 calls/)).toBeVisible();
  await expect(page.getByLabel("Demo guide")).toHaveCount(0);
});

test("the sidebar folds, stays folded, and keeps its names", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Collapse" }).click();
  await page.reload();
  await expect(page.locator(".shell.folded")).toBeVisible();
  await expect(page.getByRole("link", { name: "Projects", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect(page.locator(".shell.folded")).toHaveCount(0);
});
