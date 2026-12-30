import assert from "node:assert/strict";
import { test } from "node:test";
import { exactly } from "../../lib/exact.ts";
import { ApiError } from "../../lib/api.ts";
import { describe } from "../../lib/errors.ts";
import { nextStep, progress } from "../../lib/progress.ts";
import { activity, timeline } from "../../lib/timeline.ts";

const event = (sequence: number, type: string, role: string | null, details = {}) =>
  ({ sequence, type, role, details, step: 1, at: `2026-12-30T10:00:0${sequence % 10}Z` }) as any;
const WRITE = { tool_call_id: "t1", tool_id: "github.create_comment", action_id: "a1" };

test("hidden characters become visible", () => {
  assert.deepEqual(exactly("Close \u202eissue\u200b 41\n"), [
    { text: "Close ", hidden: false },
    { text: "U+202E", hidden: true },
    { text: "issue", hidden: false },
    { text: "U+200B", hidden: true },
    { text: " 41\n", hidden: false },
  ]);
  assert.deepEqual(exactly("Größe 漢字\tok"), [{ text: "Größe 漢字\tok", hidden: false }]);
  assert.ok(exactly("a\u{e0041}b")[1]!.hidden);
});

test("a write is one entry from the question to the outcome", () => {
  const events = [
    event(1, "run_queued", null),
    event(2, "role_activated", "updater"),
    event(3, "model_call_started", "updater"),
    event(4, "model_call_completed", "updater", { input_tokens: 10, output_tokens: 5, stop: "complete", cost_usd: "0.01" }),
    event(5, "approval_requested", "updater", WRITE),
    event(6, "approval_granted", "updater", WRITE),
    event(9, "run_resumed", "updater"),
    event(7, "tool_call_started", "updater", WRITE),
    event(8, "action_outcome_unknown", "updater", WRITE),
  ];
  const [, stage] = timeline(events, null);
  assert.deepEqual(stage!.items.map((i) => i.kind), ["model", "tool"]);
  assert.deepEqual([stage!.items[0]!.tokens, stage!.items[0]!.cost], [15, "0.01"]);
  assert.equal(stage!.items[1]!.status, "Unknown whether it happened");
  assert.deepEqual(stage!.items[1]!.lines.map((l) => l.text), [
    "Asked for your approval", "Approved", "Sent", "Unknown whether it happened",
  ]);
});

test("a rejected write stays rejected, and an unpriced call has no price", () => {
  const events = [
    event(1, "role_activated", "updater"),
    event(2, "approval_requested", "updater", WRITE),
    event(3, "approval_rejected", "updater", WRITE),
    event(4, "tool_call_completed", "updater", { ...WRITE, status: "error", error: "rejected" }),
    event(5, "model_call_started", "updater"),
    event(6, "model_call_completed", "updater", { input_tokens: 1, output_tokens: 1, stop: "complete" }),
  ];
  const items = timeline(events, null)[0]!.items;
  assert.equal(items[0]!.status, "Rejected, nothing written");
  assert.equal(items[1]!.cost, null);
});

test("the picture shows who works, waits and stopped", () => {
  const events = [event(1, "role_activated", "a"), event(2, "role_activated", "b")];
  const states = (status: string, current: string | null) =>
    Object.values(activity({ status, current_role: current } as any, events, ["a", "b", "c"])).map((x) => x.state);
  assert.deepEqual(states("running", "b"), ["done", "active", "idle"]);
  assert.deepEqual(states("awaiting_approval", "b"), ["done", "waiting", "idle"]);
  assert.deepEqual(states("failed", "b"), ["done", "stopped", "idle"]);
  assert.deepEqual(states("succeeded", null), ["done", "done", "idle"]);
  const lead = (status: string) => activity({ status, current_role: "b" } as any, events, ["a", "b"], "a").a!.state;
  assert.deepEqual([lead("running"), lead("succeeded")], ["paused", "done"]);
});

test("the list says what comes next", () => {
  const project = {
    documents: 1, brief_confirmed: true, latest_version: 2, approved_version: 1,
    design_active: false, runs: 0, waiting_approvals: 0,
  } as any;
  assert.equal(nextStep(project).text, "Review the design");
  assert.equal(nextStep({ ...project, approved_version: 2 }).page, "runs");
  assert.equal(progress({ ...project, waiting_approvals: 1 })[2]!.state, "decide");
  // A run may be active or failed, so having one is never shown as done.
  assert.equal(progress({ ...project, approved_version: 2, runs: 3 })[2]!.state, "now");
  assert.deepEqual(progress({ ...project, documents: 0, brief_confirmed: null, latest_version: null, approved_version: null }).map((p) => p.state), ["now", "later", "later"]);
});

test("errors are explained without guessing", () => {
  assert.match(describe(new ApiError(0, "api_reply_lost")), /unknown whether this was received/);
  assert.equal(describe(new ApiError(409, "brand_new_code")), "Brand new code");
});
