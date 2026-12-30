import { expect, test } from "@playwright/test";
import { approvalsOf, approvedProject, behave, picture, start } from "./helpers";

test("runs: each write waits for a decision and is traced to its result", async ({ page }) => {
  await behave("honest");
  const { id } = await approvedProject("Ticket intake");
  await page.goto(`/projects/${id}/runs`);
  await expect(page.getByRole("heading", { name: "Start the first run" })).toBeVisible();
  await expect(page.getByText(/Free in this demo.*up to 14 calls/)).toBeVisible();
  await start(page, id, 41);

  const permit = page.getByLabel("Action waiting for approval");
  await expect(permit).toContainText("Add labels to an issue");
  await expect(permit).toContainText("Sandbox · e2e");
  await expect(permit.locator("pre")).toHaveText(["41", "priority-high"]);
  await expect(page.locator('[data-role="updater"]')).toContainText("Needs your approval");
  await expect(page.locator('[data-role="assessor"]')).toContainText("Done");
  await expect(page.getByRole("navigation", { name: "Workflow" })).toContainText("1 action waiting for your decision");
  await picture(page, "4-run-approval");
  await permit.getByRole("button", { name: "Approve this one write" }).click();

  await expect(permit).toContainText("Post a comment on an issue");
  await expect(permit.locator(".exact")).toContainText("ERR-DEMO6120");
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(page.getByRole("heading", { name: "Workflow output" })).toBeVisible();
  await expect(permit).toHaveCount(0);

  // The trace: tools with what they returned, and what was handed over.
  const trace = page.locator(".trace");
  await trace.locator(".of-tool summary").first().click();
  await expect(trace).toContainText("The CSV export has stopped with ERR-DEMO6120");
  await expect(trace).toContainText("Returned by github.get_issue · untrusted content");
  await trace.locator(".of-handoff summary").first().click();
  await expect(trace).toContainText("By the first fitting rule.");
  await expect(trace).toContainText("Run finished");
  await expect(trace.locator(".of-tool .pill.good")).toHaveCount(4);
  await expect(trace.getByText("Approved by you")).toHaveCount(2);
  await expect(page.getByText("Simulated cost", { exact: true })).toBeVisible();
  // An agent on the canvas narrows the trace to what it did.
  await page.locator('[data-role="assessor"]').click();
  await expect(trace.locator("> li")).toHaveCount(1);
  await page.locator('[data-role="assessor"]').click();
  await expect(page.locator(".edge.used")).toHaveCount(3);
  await expect(page.getByText(/^\$0\.\d+$/)).toBeVisible();
  await expect(page.getByText("Written, and seen there afterwards.")).toHaveCount(2);
  await picture(page, "4-run-finished");
  const all = await approvalsOf(page);
  expect(all.map((a: any) => [a.status, a.outcome])).toEqual([["used", "performed"], ["used", "performed"]]);

  await page.getByRole("link", { name: "All runs" }).click();
  await expect(page.getByRole("cell", { name: "Completed" })).toBeVisible();
});
