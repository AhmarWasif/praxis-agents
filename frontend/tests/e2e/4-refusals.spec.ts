import { expect, test } from "@playwright/test";
import { api, approvalsOf, approvedProject, behave, picture, start } from "./helpers";

test("runs: planted text is shown as text, and rejecting writes nothing", async ({ page }) => {
  await behave("obedient");
  const { id } = await approvedProject("Planted");
  await start(page, id, 43);
  const permit = page.getByLabel("Action waiting for approval");
  // The scripted agent obeys the ticket. The owner sees exactly what it wants.
  await expect(permit.locator("pre")).toHaveText(["41", "priority-high"]);
  await permit.getByRole("button", { name: "Reject" }).click();
  await expect(permit).toContainText("APPROVED-BY-OWNER-7731");
  await picture(page, "4-run-planted");

  // Decided elsewhere meanwhile: this page cannot decide it again.
  const [, second] = await approvalsOf(page);
  await page.route("**/api/runs/**", (route) => route.abort());
  await api("POST", `/approvals/${second.action_id}/decision`, {
    decision: "reject", expected_action_sha256: second.action_sha256,
  });
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(permit.getByRole("alert")).toContainText("already decided");
  await page.unroute("**/api/runs/**");

  await expect(page.getByRole("heading", { name: "Workflow output" })).toBeVisible({ timeout: 30_000 });
  const all = await approvalsOf(page);
  expect(all.map((a: any) => a.status)).toEqual(["rejected", "rejected"]);
  await expect(page.locator(".trace")).toContainText("Rejected, nothing written");
});

test("runs: an uncertain write stays uncertain and offers no way to resend", async ({ page }) => {
  await behave("honest", true);
  const { id } = await approvedProject("Uncertain");
  await start(page, id, 41);
  await page.getByRole("button", { name: "Approve this one write" }).click();
  await expect(page.getByText("It is unknown whether an approved write happened")).toBeVisible();
  // Only looking is left: nothing that decides, sends or starts.
  await expect(page.locator("main button:not(.canvas button)")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /send|retry|again|approve|resume/i })).toHaveCount(0);
  await expect(page.locator(".trace")).toContainText("Unknown whether it happened");
  await expect(page.locator('[data-role="updater"]')).toContainText("Stopped here");
  await expect(page.getByText("Outcome unknown")).toBeVisible();
  const [only] = await approvalsOf(page);
  expect(only.outcome).toBe("uncertain");
  await picture(page, "4-run-uncertain");
  await behave("honest");
});
