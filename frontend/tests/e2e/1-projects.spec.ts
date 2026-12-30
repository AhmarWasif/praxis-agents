import { expect, test } from "@playwright/test";
import { api, picture, TOKEN } from "./helpers";

test("projects: from an empty list to a listed project", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(`${m.text()} ${m.location().url}`));
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/");
  await expect(page.getByText("No projects yet.")).toBeVisible();
  await expect(page.getByText("Scripted demo", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "New project" }).click();
  const create = page.getByRole("button", { name: "Create project" });
  await expect(create).toBeDisabled();
  await page.getByLabel("Name").fill("<img src=x onerror=alert(1)> Intake");
  await page.getByLabel("Objective").fill("Sort every ticket.");
  await create.click();
  await page.waitForURL(/\/projects\/[0-9a-f-]+\/discovery$/);

  await api("POST", "/projects", {
    name: "Travel expenses",
    objective: "Check each claim against the travel policy and prepare the decision for finance.",
  });
  await page.getByRole("link", { name: "Projects", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Travel expenses" })).toBeVisible();
  // A name is text, whatever it looks like.
  await expect(page.getByRole("heading", { name: "<img src=x" })).toBeVisible();
  await expect(page.locator(".project img")).toHaveCount(0);
  await expect(page.locator(".card-foot", { hasText: "Add documents" })).toHaveCount(2);
  await picture(page, "1-projects");
  expect(errors).toEqual([]);
});

test("the browser never gets the token, and other sites cannot act", async ({ page, request }) => {
  const seen: string[] = [];
  page.on("response", async (reply) => {
    seen.push(JSON.stringify(reply.headers()), await reply.text().catch(() => ""));
  });
  page.on("request", (r) => seen.push(JSON.stringify(r.headers()), r.url()));
  const reply = await page.goto("/");
  await expect(page.getByRole("heading", { name: "Projects", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Travel expenses" })).toBeVisible();
  await expect(page.getByText("Scripted demo", { exact: true })).toBeVisible();
  expect(seen.length).toBeGreaterThan(10);
  expect(seen.filter((text) => text.includes(TOKEN))).toEqual([]);
  expect(reply!.headers()["content-security-policy"]).toContain("connect-src 'self'");

  const before = (await api("GET", "/projects")).projects.length;
  const body = { name: "Planted", objective: "From elsewhere." };
  for (const origin of ["http://evil.example", "null"]) {
    const planted = await request.post("/api/projects", { data: body, headers: { origin } });
    expect(planted.status()).toBe(403);
  }
  for (const path of ["/", "/api/projects"]) {
    const other = await request.get(path, { headers: { host: "evil.example" } });
    expect(other.status()).toBe(403);
  }
  expect((await api("GET", "/projects")).projects.length).toBe(before);
});
