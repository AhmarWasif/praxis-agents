/** What went wrong, in words. The API only sends codes. */

import { ApiError } from "./api.ts";

const TEXT: Record<string, string> = {
  // The connection
  app_unreachable: "The app’s own server does not answer. Is it still running?",
  api_unreachable: "The Praxis API does not answer. Start it and try again.",
  api_reply_lost:
    "No reply arrived, so it is unknown whether this was received. Reload and look at the current state before you try again.",
  app_not_configured:
    "The app has no API token. Set PRAXIS_API_TOKEN in frontend/.env.local and restart it.",
  missing_or_wrong_token:
    "The API refused the app’s token. It must be the same in backend/.env and frontend/.env.local.",
  server_not_configured: "The API is missing a setting.",
  database_unavailable: "The database cannot be reached right now.",
  busy: "The server is reading another document. Try again in a moment.",
  not_found: "This does not exist.",
  no_such_run: "This run does not exist.",
  too_large: "This is too large",
  request_too_large: "This is too large.",
  api_token_not_configured: "The API has no token. Set PRAXIS_API_TOKEN in backend/.env.",
  // The public site
  not_signed_in: "You are not signed in any more.",
  no_session: "This demo session has ended.",
  not_the_owner: "This account does not own this Praxis.",
  sign_in_check_unavailable: "Your sign-in cannot be checked right now. Try again in a moment.",
  demo_full: "The demo has had all the visitors it takes in a day. It starts again at 04:00 UTC.",
  demo_unavailable: "The demo does not answer right now. Try again in a minute.",
  demo_limit: "This demo session has reached its limit",
  demo_sample_only: "The demo works with its own document only.",
  // Something changed meanwhile
  stale_sources: "The documents changed since you opened this page. Reload it.",
  stale_task: "Something newer was started meanwhile. Reload the page.",
  stale_brief: "There is a newer brief. Reload the page.",
  stale_revision: "The brief changed since you opened it. Reload the page.",
  stale_version: "There is a newer version of this design. Reload the page.",
  stale_draft: "This is not the design you were looking at. Reload the page.",
  design_task_active: "Praxis is already working on this project.",
  sources_changed: "The documents changed after this brief was written.",
  decisions_would_be_discarded:
    "The latest brief holds decisions of yours, which a new brief would not contain.",
  brief_extracted_again: "A newer brief was extracted from the documents.",
  // Rules
  brief_not_confirmed: "Confirm the brief first.",
  questions_not_acknowledged: "Some questions are still open. Accept them first.",
  not_ready_for_approval: "This design cannot be approved: something still blocks it.",
  tools_or_limits_changed:
    "The tools or limits of this server changed after the design was made.",
  design_record_not_verified: "The stored record of this design does not add up.",
  needs_not_accepted: "Accept every listed item, and nothing else, to approve.",
  version_not_approved: "This version is not approved.",
  version_superseded: "A newer version was approved, so this one starts no more runs.",
  workflow_incompatible: "This workflow no longer fits the server’s tools or limits.",
  request_id_reused: "This start was already used for something else.",
  already_decided: "This action was already decided.",
  approval_expired: "The time to decide ran out. Nothing was written.",
  action_does_not_match: "This is not the action you were shown. Reload the page.",
  // A document
  document_refused: "This document cannot be used",
  invalid_request: "Some of this was not accepted",
};

const PROBLEMS: Record<string, string> = {
  unknown_id: "names something that does not exist",
  no_change: "would change nothing",
  already_answered: "is already answered",
  unknown_question: "names an unknown question",
  contradiction_not_settled: "leaves the contradiction open",
  text_not_storable: "contains characters that cannot be stored",
  string_too_long: "is too long",
  string_too_short: "is empty",
  missing: "is missing",
};

export interface ProblemItem {
  path: string;
  code: string;
}

export function problemsOf(error: unknown): ProblemItem[] {
  const listed = error instanceof ApiError ? error.details.problems : null;
  return Array.isArray(listed) ? (listed as ProblemItem[]) : [];
}

export function words(code: string): string {
  const text = code.replaceAll("_", " ").replaceAll(".", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function describe(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something unexpected went wrong in this page.";
  const { explanation } = error.details;
  const base = TEXT[error.code] ?? words(error.code);

  if (error.code === "too_large") return `${base}. The limit is ${error.details.megabytes ?? 5} MB.`;
  if (error.code === "demo_limit") {
    const { what, most } = error.details;
    return `${base}${typeof most === "number" ? ` of ${most} ${words(String(what)).toLowerCase()}` : ""}. Leave the demo and start it again for a new one.`;
  }
  if (typeof explanation === "string") return `${base}: ${explanation}.`;
  const problems = problemsOf(error);
  if (!problems.length) return base;
  const list = problems
    .slice(0, 5)
    .map((p) => `${p.path || "the request"} ${PROBLEMS[p.code] ?? words(p.code).toLowerCase()}`);
  return `${base}: ${list.join("; ")}.`;
}
