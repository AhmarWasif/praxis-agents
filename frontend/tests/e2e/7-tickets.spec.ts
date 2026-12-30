import { expect, test } from "@playwright/test";
import { api, approvedProject, picture, start } from "./helpers";

const demoProject = async (name: string) => {
  const demo = await api("GET", "/demo");
  return (await approvedProject(name, demo.document.text, demo.answers)).id;
};

// Issue 41 once got the scripted facts of issue 32 here.
test("in the demo, a ticket gets its own facts and never those of another", async ({ page }) => {
  const id = await demoProject("Any ticket");
  const permit = page.getByLabel("Action waiting for approval");
  const output = page.getByLabel("Workflow output");

  await start(page, id, 41);
  await expect(permit.locator("pre")).toHaveText(["41", "priority-high"]);
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(permit).toContainText("Error code: ERR-DEMO6120");
  await permit.getByRole("button", { name: "Approve this one write" }).click();
  await expect(output).toContainText("ERR-DEMO6120");
  await expect(output).toContainText("high");
  await picture(page, "7-issue-41");
});

test("in the demo, a number without a ticket gets no made-up facts and no writes", async ({ page }) => {
  const id = await demoProject("No such ticket");
  const output = page.getByLabel("Workflow output");
  await start(page, id, 99);
  await expect(output).toContainText("needs-information");
  await expect(output).toContainText("Check the issue number");
  await expect(page.getByRole("heading", { name: "Action decisions" })).toHaveCount(0);
  expect((await api("GET", `/runs/${page.url().split("/").at(-1)}/approvals`)).approvals).toEqual([]);
});
