import { expect, test, type Page } from "@playwright/test";
import { api, behave, confirmedProject, picture } from "./helpers";

const versionsOf = async (id: string) =>
  (await api("GET", `/projects/${id}/workflow-versions`)).versions;

const edges = async (page: Page) =>
  (await page.locator("path[data-edge]").evaluateAll((all) => all.map((e) => e.getAttribute("data-edge")!))).sort();

test("studio: from a confirmed brief to an approved design, and an edit of it", async ({ page }) => {
  await behave("honest");
  const { id } = await confirmedProject("Ticket intake");
  await page.goto(`/projects/${id}/studio`);
  await expect(page.getByText(/Free in this demo.*up to 8 calls/)).toBeVisible();
  await page.getByRole("button", { name: "Design the workflow" }).click();

  const team = page.getByRole("figure");
  await expect(team).toBeVisible({ timeout: 40_000 });
  await expect(team.locator(".node.terminal")).toHaveCount(2);
  await expect(team.locator(".node:not(.terminal)")).toHaveCount(2);
  // Exactly the lines of the configuration, no more.
  expect(await edges(page)).toEqual(["finish", "handoff:assessor:updater", "start"]);
  await expect(team).toContainText("hands off to");
  await expect(team.locator('[data-role="updater"] .node-tool.write')).toHaveCount(2);
  await expect(team.locator('[data-role="assessor"] .node-tool.write')).toHaveCount(0);
  await team.locator('[data-role="updater"]').click();
  await expect(page.getByRole("heading", { name: "Updater" })).toBeVisible();
  await expect(team.locator(".edge.near")).toHaveCount(2);
  // The inspector: by pointer and by keys.
  await page.getByRole("tab", { name: "Tools" }).click();
  await expect(page.getByRole("tabpanel")).toContainText("Approval for every use");
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "Policies" })).toBeFocused();
  await expect(page.getByRole("tabpanel")).toContainText("R2");
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tabpanel")).toContainText("delivers the workflow output");
  await team.locator('[data-role="output"]').click();
  await expect(page.getByRole("heading", { name: "Workflow output" })).toBeVisible();
  // Zoom, and back to all of it.
  const zoom = team.getByLabel("Zoom level");
  const fit = await zoom.textContent();
  await team.getByRole("button", { name: "Zoom in" }).click();
  await expect(zoom).not.toHaveText(fit!);
  await team.getByRole("button", { name: "Fit to view" }).click();
  await expect(zoom).toHaveText(fit!);

  // Approving names every write the workflow may ask for.
  const approve = page.getByRole("button", { name: "Approve design" });
  await expect(approve).toBeDisabled();
  await picture(page, "3-studio-review");
  const box = page.getByLabel("Design approval");
  await box.getByRole("checkbox").nth(0).check();
  await expect(approve).toBeDisabled();
  await expect(page.getByText("Select N3 to approve")).toBeVisible();
  await box.getByRole("checkbox").nth(1).check();
  await approve.click();
  await expect(page.getByRole("link", { name: "Go to Execution" })).toBeVisible();
  const [first] = await versionsOf(id);
  expect(first.approved_at).not.toBeNull();

  // An edit that does not add up is refused by code, for free.
  await page.getByRole("button", { name: "Edit this design" }).click();
  const updater = page.getByRole("group", { name: "Updater" });
  const send = page.getByRole("button", { name: "Send for review" });
  await expect(send).toBeDisabled();
  await updater.getByLabel("github.create_comment").uncheck();
  await page.getByRole("button", { name: "Check for free" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText("Some of this was not accepted");
  await expect(send).toBeDisabled();
  await picture(page, "3-studio-edit-refused");

  // The comment is left to a person instead.
  const need = page.getByRole("group", { name: /^N3/ });
  await need.getByLabel("Met by").selectOption("recommend_only");
  await need.getByLabel("Reason").fill("The support team writes the comment.");
  await page.getByRole("button", { name: "Check for free" }).click();
  await expect(page.getByText("Passes the checks")).toBeVisible();
  await expect(page.getByText("Left to a person: Post one comment on the issue.")).toBeVisible();
  // Changing anything after the check means checking again.
  await updater.getByLabel("Goal").fill("Record the category on the ticket.");
  await expect(send).toBeDisabled();
  await page.getByRole("button", { name: "Check for free" }).click();
  await send.click();
  await expect(page.getByLabel("Shown version").locator("option:checked")).toHaveText("Version 2, your edit", { timeout: 40_000 });
  await expect(box.getByRole("checkbox")).toHaveCount(2);
  await expect(box.getByRole("checkbox").nth(0)).not.toBeChecked();
  const all = await versionsOf(id);
  expect(all.map((v: any) => !!v.approved_at)).toEqual([true, false]);

  // The earlier version can be looked at, not used.
  await page.getByLabel("Shown version").selectOption({ index: 1 });
  await expect(page.getByText("This is an earlier version")).toBeVisible();
  await expect(page.getByText(/This one still runs until you approve a newer one\./)).toBeVisible();
  await expect(page.getByRole("button", { name: "Edit this design" })).toHaveCount(0);
});

test("studio: a coordinator and its specialists", async ({ page }) => {
  await behave("coordinated");
  const { id } = await confirmedProject("Coordinated intake");
  await page.goto(`/projects/${id}/studio`);
  await page.getByRole("button", { name: "Design the workflow" }).click();
  const team = page.getByRole("figure");
  await expect(team).toBeVisible({ timeout: 40_000 });
  await expect(team.locator(".node:not(.terminal)")).toHaveCount(3);
  await expect(team.locator('[data-role="lead"]')).toContainText("Coordinator");
  expect(await edges(page)).toEqual(["finish", "report:assessor", "report:updater", "start", "task:assessor", "task:updater"]);
  await expect(team).toContainText("reports back to Lead: category, reason, error code");
  await picture(page, "3-studio-coordinator");
});
