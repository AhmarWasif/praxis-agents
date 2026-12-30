import { expect, test } from "@playwright/test";
import { behave, picture } from "./helpers";

test("the whole way in the browser: from a document to a finished run", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await behave("coordinated");
  await page.goto("/");
  await page.getByRole("button", { name: "New project" }).first().click();
  await page.getByLabel("Name").fill("Support ticket intake");
  await page.getByLabel("Objective").fill("Give one support ticket its category, record it on the ticket, and report what was done.");
  await page.getByRole("button", { name: "Create project" }).click();
  await page.locator("input[type=file]").setInputFiles("../backend/e2e/document.md");
  await page.getByRole("button", { name: "Extract requirements" }).click();
  await page.getByRole("button", { name: "Confirm brief" }).click();
  await page.getByRole("link", { name: "Go to Agent Studio" }).click();
  await page.getByRole("button", { name: "Design the workflow" }).click();
  const design = page.getByLabel("Design approval");
  await design.getByRole("checkbox").nth(0).check();
  await design.getByRole("checkbox").nth(1).check();
  await design.getByRole("button", { name: "Approve design" }).click();
  await page.getByRole("link", { name: "Go to Execution" }).click();
  await page.getByRole("radio", { name: "Another ticket" }).check();
  await page.getByLabel("issue number").fill("41");
  await page.getByRole("button", { name: "Start run" }).click();
  const permit = page.getByLabel("Action waiting for approval");
  await expect(permit).toContainText("Add labels");
  await page.setViewportSize({ width: 390, height: 844 });
  await picture(page, "5-phone-approval");
  // Nothing may push the page sideways on a small screen.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.setViewportSize({ width: 1440, height: 900 });
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(permit).toContainText("Post a comment");
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(page.getByRole("heading", { name: "Workflow output" })).toBeVisible();
  await picture(page, "5-coordinated-run");
  await page.getByRole("link", { name: "Projects", exact: true }).click();
  await expect(page.locator(".card")).toContainText("1 run");
  // Its height is that of its content.
  expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeLessThanOrEqual(900);
  await picture(page, "5-projects");
  expect(errors).toEqual([]);
});
