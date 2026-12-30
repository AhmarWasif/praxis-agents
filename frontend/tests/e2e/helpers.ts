import { mkdirSync, readFileSync } from "node:fs";
import { expect, type Page } from "@playwright/test";

export const TOKEN = "only-for-the-browser-tests-0123456789";
const API = `http://127.0.0.1:${8123 + Number(process.env.PRAXIS_TEST_SLOT ?? 0)}`;

/** The API itself, past the app. Only for setting up and for checking. */
export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const reply = await fetch(API + path, {
    method,
    headers: { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const json = await reply.json();
  expect(reply.ok, `${path}: ${JSON.stringify(json)}`).toBe(true);
  return json as T;
}

export const behave = (behaviour: string, lose_replies = false) =>
  api("POST", "/test/behaviour", { behaviour, lose_replies });

/** Saved only when PRAXIS_SCREENSHOTS names a folder. */
export async function picture(page: Page, name: string) {
  const folder = process.env.PRAXIS_SCREENSHOTS;
  if (!folder) return;
  mkdirSync(folder, { recursive: true });
  await page.screenshot({ path: `${folder}/${name}.png`, fullPage: true });
}

async function finished(taskId: string) {
  for (let n = 0; n < 80; n++) {
    const task = await api("GET", `/design-tasks/${taskId}`);
    if (task.status === "succeeded") return task;
    expect(["queued", "running"]).toContain(task.status);
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error("the task did not end");
}

type Answers = { question: string; answer: string }[];

/** A project with a confirmed brief, made without the browser. */
export async function confirmedProject(
  name: string, text = readFileSync("../backend/e2e/document.md", "utf8"), answers: Answers = [],
) {
  const project = await api("POST", "/projects", { name, objective: "Give one ticket its category and report it." });
  const reply = await fetch(`${API}/projects/${project.id}/documents`, {
    method: "POST",
    headers: { authorization: `Bearer ${TOKEN}`, "x-file-name": "document.md" },
    body: text,
  });
  expect(reply.status).toBe(201);
  const started = await api("POST", `/projects/${project.id}/briefs`, { sources_revision: 1, last_task_id: null });
  const task = await finished(started.task_id);
  let brief = await api("GET", `/briefs/${task.brief_id}`);
  if (answers.length) {
    const decisions = answers.map(({ question, answer }) => ({
      question_id: brief.brief.questions.find((q: any) => q.question === question).id, text: answer,
    }));
    brief = await api("POST", `/briefs/${brief.id}/decisions`, { expected_sha256: brief.sha256, decisions });
  }
  await api("POST", `/briefs/${brief.id}/confirm`, { expected_sha256: brief.sha256 });
  return { id: project.id as string, brief, taskId: started.task_id as string };
}

/** The same, with a design that is approved with all it asks for. */
export async function approvedProject(name: string, text?: string, answers?: Answers) {
  const { id, brief, taskId } = await confirmedProject(name, text, answers);
  const started = await api("POST", `/briefs/${brief.id}/designs`, {
    expected_sha256: brief.sha256, last_task_id: taskId, acknowledged_question_ids: [],
  });
  const task = await finished(started.task_id);
  const version = await api("GET", `/workflow-versions/${task.version_id}`);
  await api("POST", `/workflow-versions/${version.id}/approve`, {
    expected_draft_sha256: version.draft_sha256,
    accepted_need_ids: [...version.write_requests, ...version.needs_acceptance].map((n: any) => n.need_id),
  });
  return { id, versionId: version.id as string };
}

/** The ID of the run that is shown, and its approvals as the API has them. */
export const approvalsOf = async (page: Page) =>
  (await api("GET", `/runs/${page.url().split("/").at(-1)}/approvals`)).approvals;

export async function start(page: Page, projectId: string, issue: number) {
  await page.goto(`/projects/${projectId}/runs`);
  await page.getByRole("radio", { name: "Another ticket" }).check();
  await page.getByLabel("issue number").fill(String(issue));
  await page.getByRole("button", { name: "Start run" }).click();
  await page.waitForURL(/\/runs\/[0-9a-f-]+$/);
}
