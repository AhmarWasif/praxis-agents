/** Turns the recorded events of a run into what each role did, in order. The
 * contents of tool calls and handovers come from the trace, by their IDs.
 */

import type { Schemas } from "./api.ts";

type Event = Schemas["EventView"];
type Trace = Schemas["TraceView"];
type Run = Schemas["RunView"];

/** What an agent is doing, for the canvas. */
export interface RoleActivity {
  state: "idle" | "active" | "waiting" | "paused" | "done" | "stopped";
  note: string;
}

export interface Line {
  text: string;
  at: string;
}

export interface Item {
  key: string;
  kind: "model" | "tool" | "handoff" | "note";
  at: string;
  tone: "" | "good" | "bad" | "act" | "busy";
  title: string;
  status: string;
  lines: Line[]; // what happened to it, in order
  tokens?: number;
  cost?: string | null;
  seconds?: number;
  call?: Trace["tool_calls"][number];
  handoff?: Trace["handoffs"][number];
  decision?: "Approved by you" | "Rejected by you";
}

export interface Stage {
  key: string;
  role: string | null;
  at: string;
  items: Item[];
}

const NOTES: Partial<Record<Event["type"], [title: string, tone: Item["tone"]]>> = {
  run_queued: ["Run queued", ""],
  run_started: ["Run started", ""],
  run_resumed: ["Run continued", ""],
  run_interrupted: ["The worker stopped in the middle", "bad"],
  run_succeeded: ["Run finished", "good"],
  run_failed: ["Run failed", "bad"],
};

const say = (value: unknown) => String(value ?? "").replaceAll("_", " ");

export function timeline(events: Event[], trace: Trace | null): Stage[] {
  const stages: Stage[] = [];
  const tools = new Map<string, Item>();
  let model: Item | null = null;
  const place = (event: Event, item: Item) => {
    const last = stages.at(-1);
    if (last && last.role === event.role) last.items.push(item);
    else stages.push({ key: `s${event.sequence}`, role: event.role, at: event.at, items: [item] });
    return item;
  };

  for (const [index, event] of events.entries()) {
    const { type, details, at, sequence } = event;
    const item = (kind: Item["kind"], title: string, status = "", tone: Item["tone"] = ""): Item => ({
      key: `e${sequence}`, kind, at, tone, title, status, lines: [],
    });
    const id = details.tool_call_id as string | undefined;

    // After a decision the worker takes the run up again: nothing of note.
    if (type === "run_resumed" && events[index - 1]?.type.startsWith("approval_")) continue;
    if (type === "role_activated") {
      stages.push({ key: `s${sequence}`, role: event.role, at, items: [] });
    } else if (type === "model_call_started") {
      model = place(event, item("model", "Model call", "Thinking", "busy"));
    } else if (type === "model_call_completed" || type === "model_call_failed") {
      const target = model ?? place(event, item("model", "Model call"));
      model = null;
      if (type === "model_call_failed") {
        target.status = `Failed: ${say(details.error)}${details.retry ? ", tried again" : ""}`;
        target.tone = "bad";
      } else {
        target.status = details.stop === "complete" ? "" : say(details.stop);
        target.tone = "";
        target.tokens = Number(details.input_tokens ?? 0) + Number(details.output_tokens ?? 0);
        target.cost = (details.cost_usd as string | undefined) ?? null;
        target.seconds = (Date.parse(at) - Date.parse(target.at)) / 1_000;
      }
    } else if (type === "output_rejected") {
      place(event, item("note", "The reply was refused and sent back", say(details.code), "bad"));
    } else if (type === "tool_request_blocked") {
      place(event, item("note", "A tool request was blocked", say(details.reason), "bad"));
    } else if (type === "handoff_recorded") {
      const handoff = trace?.handoffs.find((h) => h.id === details.handoff_id);
      const title =
        details.kind === "delegate" ? `Delegates to ${say(details.to_role)}` : `Hands off to ${say(details.to_role)}`;
      place(event, { ...item("handoff", title), handoff });
    } else if (id) {
      let tool = tools.get(id);
      if (!tool) {
        tool = place(event, {
          ...item("tool", String(details.tool_id ?? "a tool")),
          call: trace?.tool_calls.find((c) => c.id === id),
        });
        tools.set(id, tool);
      }
      apply(tool, event);
      if (type === "run_interrupted") place(event, item("note", NOTES[type]![0], "", "bad"));
    } else {
      const [title, tone] = NOTES[type] ?? [say(type), ""];
      const why = type === "run_failed" ? say(details.code) : type === "run_interrupted" ? `during ${say(details.during)}` : "";
      place(event, item("note", title, why, tone as Item["tone"]));
    }
  }
  return stages.filter((stage) => stage.role || stage.items.length);
}

function apply(tool: Item, { type, details, at }: Event): void {
  const now = (status: string, tone: Item["tone"], line = status) => {
    tool.status = status;
    tool.tone = tone;
    tool.lines.push({ text: line, at });
  };
  switch (type) {
    case "approval_requested":
      return now("Waiting for your decision", "act", "Asked for your approval");
    case "approval_granted":
      tool.decision = "Approved by you";
      return now("Approved, not sent yet", "act", "Approved");
    case "approval_rejected":
      tool.decision = "Rejected by you";
      return now("Rejected, nothing written", "bad", "Rejected");
    case "approval_expired":
      return now("Expired, nothing written", "bad", "The time to decide ran out");
    case "tool_call_started":
      return now("Running", "busy", "Sent");
    case "tool_call_completed":
      tool.seconds = details.seconds as number | undefined;
      // A rejected write also "completes", with an error. Keep the reason.
      if (details.status === "ok") return now("Done", "good");
      if (tool.status.startsWith("Rejected")) return;
      return now(`Error: ${say(details.error)}`, "bad");
    case "action_outcome_unknown":
      return now("Unknown whether it happened", "bad");
    case "action_reconciled":
      return now(`Settled: ${say(details.outcome)}`, details.outcome === "performed" ? "good" : "", "Looked it up without sending again");
    case "run_interrupted":
      return now("The worker stopped during this", "bad");
    case "run_failed":
      return now(`Run failed: ${say(details.code)}`, "bad");
  }
}

/** What each agent in the picture is doing. */
export function activity(run: Run, events: Event[], roles: string[], coordinator?: string): Record<string, RoleActivity> {
  const seen = new Set(events.filter((e) => e.type === "role_activated").map((e) => e.role));
  const open = !["succeeded", "failed"].includes(run.status);
  const entries = roles.map((id): [string, RoleActivity] => {
    if (id === run.current_role && run.status !== "succeeded") {
      if (run.status === "running") return [id, { state: "active", note: "Working" }];
      if (run.status === "awaiting_approval") return [id, { state: "waiting", note: "Needs your approval" }];
      if (run.status === "failed" || run.status === "interrupted") return [id, { state: "stopped", note: "Stopped here" }];
    }
    // It has given out work and is not finished before the run is.
    if (id === coordinator && seen.has(id) && open) return [id, { state: "paused", note: "Waiting for a report" }];
    if (seen.has(id)) return [id, { state: "done", note: "Done" }];
    return [id, { state: "idle", note: open ? "Not started" : "Not used" }];
  });
  return Object.fromEntries(entries);
}
