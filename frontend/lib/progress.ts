/** How far a project is, from what the API lists. */

import type { Schemas } from "./api.ts";

type Project = Schemas["ProjectListItem"];
export type Page = "discovery" | "studio" | "runs";

export interface StageInfo {
  page: Page;
  name: string;
  state: "done" | "now" | "later" | "decide";
  text: string;
}

const plural = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`;

export function progress(project: Project): StageInfo[] {
  const { brief_confirmed: brief, latest_version: latest, approved_version: approved } = project;
  const discovery = !project.documents
    ? "Add documents"
    : brief === null
      ? "Ready to extract"
      : brief
        ? "Brief confirmed"
        : "Brief to review";
  // An approved version can run until a newer one is approved.
  const studio =
    latest === null
      ? brief ? "Ready to design" : "Needs a confirmed brief"
      : latest === approved
        ? `Version ${approved} approved`
        : `Version ${latest} to review`;
  const runs = project.waiting_approvals
    ? `${plural(project.waiting_approvals, "action")} waiting for your decision`
    : project.runs
      ? plural(project.runs, "run")
      : approved !== null
        ? "Ready to run"
        : "Needs an approved design";
  // There is no end to running: a tick there could be read as a finished run.
  const done = [brief === true, approved !== null, false];
  const now = done.indexOf(false);
  return (
    [["discovery", "Discovery", discovery], ["studio", "Agent Studio", studio], ["runs", "Execution", runs]] as const
  ).map(([page, name, text], index) => ({
    page,
    name,
    text,
    state: index === 2 && project.waiting_approvals ? "decide" : done[index] ? "done" : index === now ? "now" : "later",
  }));
}

export interface Step {
  text: string;
  page: Page;
}

export function nextStep(project: Project): Step {
  const { brief_confirmed: brief, latest_version: latest } = project;
  if (project.waiting_approvals) return { text: `Decide on ${plural(project.waiting_approvals, "action")}`, page: "runs" };
  if (project.design_active) return { text: "Follow the work", page: brief ? "studio" : "discovery" };
  if (!project.documents) return { text: "Add documents", page: "discovery" };
  if (brief === null) return { text: "Extract requirements", page: "discovery" };
  if (!brief) return { text: "Review the brief", page: "discovery" };
  if (latest === null) return { text: "Design the workflow", page: "studio" };
  if (latest !== project.approved_version) return { text: "Review the design", page: "studio" };
  return { text: project.runs ? "Open execution" : "Start the first run", page: "runs" };
}
