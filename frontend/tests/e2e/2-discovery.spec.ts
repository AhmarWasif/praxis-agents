import { expect, test } from "@playwright/test";
import { api, behave, picture } from "./helpers";

const DOCUMENT = "../backend/e2e/document.md";

test("discovery: from a document to a confirmed brief", async ({ page }) => {
  await behave("asks");
  const project = await api("POST", "/projects", {
    name: "Support ticket intake",
    objective: "Give one support ticket its category, record it on the ticket, and report what was done.",
  });
  await page.goto(`/projects/${project.id}`);
  await expect(page.getByText("Add your process documents first")).toBeVisible();

  const picker = page.locator("input[type=file]");
  await picker.setInputFiles({ name: "scan.pdf", mimeType: "application/pdf", buffer: Buffer.from("not a pdf") });
  await expect(page.locator("main").getByRole("alert")).toContainText("the content does not match the file type");
  await picker.setInputFiles(DOCUMENT);
  await expect(page.getByRole("button", { name: "document.md", exact: true })).toBeVisible();
  await expect(page.getByText("Ready to extract requirements")).toBeVisible();

  // A second one, put aside again: the scripted replies know only the first.
  await page.getByRole("button", { name: "Paste text" }).click();
  await page.getByLabel("Text of the process").fill("<script>alert(1)</script> An old note.");
  await page.getByRole("button", { name: "Add document" }).click();
  await expect(page.getByText("D2 ·")).toBeVisible();
  await page.locator(".doc-list li").nth(1).getByRole("checkbox").click();
  await expect(page.getByText("Not used")).toBeVisible();
  await page.locator(".doc-list li").nth(1).getByRole("button").first().click();
  const reader = page.locator(".reader");
  await expect(reader).toContainText("<script>alert(1)</script> An old note.");
  await expect(reader).toContainText("untrusted content");

  // The price limit stands beside the button, before anything is spent.
  await expect(page.getByText(/Free in this demo.*up to 3 calls/)).toBeVisible();
  await page.getByRole("button", { name: "Extract requirements" }).click();
  await expect(page.getByRole("heading", { name: "Open questions" })).toBeVisible({ timeout: 40_000 });
  await page.getByText("Extraction details").click();
  await expect(page.getByText(/1 call · .* tokens · .* simulated/)).toBeVisible();
  const confirm = page.getByRole("button", { name: "Confirm brief" });
  await expect(confirm).toBeDisabled();
  await expect(page.getByText("1 question must be answered first.")).toBeVisible();
  await picture(page, "2-discovery-questions");

  // Every rule leads to its exact place in the document.
  await page.locator(".quote .ref").first().click();
  await expect(page.locator(".cited mark")).toHaveText("Every ticket gets exactly one category.");
  // And back: the passage names the requirements that rest on it.
  await page.locator(".cited .cites").getByRole("button", { name: "R1" }).click();
  await expect(page.locator(".item.lit")).toContainText("The first fitting category counts.");

  await page.getByRole("button", { name: "Answer" }).click();
  await page.getByLabel("Your answer").fill("A function is anything named in the product menu.");
  await page.getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByRole("heading", { name: "Requirements (4)" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Open questions" })).toHaveCount(0);

  // Take a rule out and bring it back.
  const rule = page.locator(".item", { hasText: "The first fitting category counts." });
  await rule.getByRole("button", { name: "Withdraw" }).click();
  await page.getByLabel("Your reason").fill("Not used any more.");
  await page.getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByRole("heading", { name: "Withdrawn" })).toBeVisible();
  await page.getByRole("button", { name: "Restore" }).click();
  await page.getByLabel("Your reason").fill("It is used after all.");
  await page.getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByRole("heading", { name: "Requirements (4)" })).toBeVisible();

  // Change when a rule applies.
  await page.locator(".item", { hasText: "The comment gives an error code" }).getByRole("button", { name: "Edit condition" }).click();
  await page.getByLabel("Applies when").fill("The ticket shows an error code.");
  await page.getByLabel("Your reason").fill("Only then is there one.");
  await page.getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByText("The ticket shows an error code.", { exact: true })).toBeVisible();

  await expect(page.getByRole("dialog")).toHaveCount(0);

  // Somebody else decides something: this page must not confirm what it no
  // longer shows.
  const list = await api("GET", `/projects/${project.id}/briefs`);
  const last = list.briefs.at(-1);
  await api("POST", `/briefs/${last.id}/decisions`, {
    expected_sha256: last.sha256,
    decisions: [{ text: "Be brief.", adds: [{ statement: "Be brief.", applicability: "Always." }] }],
  });
  await confirm.click();
  await expect(page.locator("main").getByRole("alert")).toContainText("There is a newer brief");
  await expect(page.getByRole("heading", { name: "Requirements (5)" })).toBeVisible();
  expect((await api("GET", `/projects/${project.id}/briefs`)).briefs.at(-1).confirmed_at).toBeNull();

  await confirm.click();
  await expect(page.getByText("Confirmed", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Agent Studio" })).toBeVisible();
  await picture(page, "2-discovery-confirmed");
  const confirmed = (await api("GET", `/projects/${project.id}/briefs`)).briefs.at(-1);
  expect(confirmed.confirmed_at).not.toBeNull();

  // A new extraction would drop the decisions, so it asks first.
  await page.getByText("Extraction details").click();
  await expect(page.getByRole("button", { name: "Extract a new brief" })).toBeDisabled();

  // Other documents: the confirmation no longer counts.
  await page.locator(".doc-list li").nth(1).getByRole("checkbox").click();
  await expect(page.getByText("The documents changed after this brief")).toBeVisible();
  await expect(page.getByText("Confirmed", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Withdraw" })).toHaveCount(0);
});
