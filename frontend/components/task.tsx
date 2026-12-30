"use client";

import { useEffect, useRef } from "react";
import { useDemo, useServer } from "@/components/shell";
import { Loading, Note, Pill } from "@/components/ui";
import type { Schemas } from "@/lib/api";
import { count, money, moment, plural } from "@/lib/format";
import { useResource } from "@/lib/use-resource";

type Task = Schemas["TaskView"];

export const isActive = (status: string) => status === "queued" || status === "running";

const KIND: Record<string, string> = {
  extract_brief: "Requirements extraction",
  design_workflow: "Workflow design",
  review_edit: "Review of your edit",
};
const FAILED: Record<string, string> = {
  reply_rejected: "The replies did not pass the checks, so nothing was saved.",
  refused: "Claude declined to answer.",
  limit_exceeded: "The limit for calls, tokens or time was reached.",
  model_error: "Claude could not be reached.",
};

/** One piece of design work, followed until it ends. ``large`` while it is the
 * only thing to look at.
 */
export function TaskStatus({ id, onEnd, large }: { id: string; onEnd: () => void; large?: boolean }) {
  const { data: task, error } = useResource<Task>(`/design-tasks/${id}`, (t) => (isActive(t.status) ? 1_200 : 0));
  const { data: log, reload } = useResource<Schemas["TaskEventList"]>(`/design-tasks/${id}/events`);
  const scripted = useDemo()?.scripted;
  const wasActive = useRef(false);
  const status = task?.status;
  const calls = task?.usage.model_calls;
  useEffect(() => {
    if (!status) return;
    void reload();
    if (isActive(status)) wasActive.current = true;
    else if (wasActive.current) {
      wasActive.current = false;
      onEnd();
    }
  }, [status, calls, reload, onEnd]);
  if (!task) return <Loading error={error} />;

  const active = isActive(task.status);
  const stage = log?.events.findLast((event) => event.type === "call_started")?.details.stage;
  return (
    <div className="stack" style={{ "--gap": "12px" } as React.CSSProperties}>
      <div className="row between">
        <strong>{KIND[task.kind] ?? "Design work"}</strong>
        <Pill busy={active} tone={active ? "design" : task.status === "succeeded" ? "good" : "bad"}>
          {task.status === "queued" ? "Queued" : active ? "In progress" : task.status === "succeeded" ? "Completed" : task.status === "failed" ? "Failed" : "Interrupted"}
        </Pill>
      </div>
      {active && large && <Steps kind={task.kind} running={task.status === "running"} stage={stage} />}
      {task.status === "failed" && (
        <Note tone="bad">{FAILED[task.failure_code ?? ""] ?? "This did not work."} You can start it again.</Note>
      )}
      {task.status === "interrupted" && (
        <Note tone="bad">The worker stopped in the middle. An operator has to settle this before anything new starts.</Note>
      )}
      <Spent usage={task.usage} />
      <span className="small muted">{scripted ? "Scripted replies" : task.model} · {moment(task.created_at)}</span>
    </div>
  );
}

/** Only what the recorded events say: queued, and whose turn it is. */
function Steps({ kind, running, stage }: { kind: string; running: boolean; stage: unknown }) {
  const names =
    kind === "extract_brief"
      ? ["Queued for the worker", "The documents are read, code checks every quote"]
      : kind === "review_edit"
        ? ["Queued for the worker", "The Reviewer checks your edit"]
        : ["Queued for the worker", "The Architect drafts the team, code checks it", "The Reviewer looks for what was missed"];
  const now = !running ? 0 : stage === "reviewer" ? names.length - 1 : 1;
  return (
    <ol className="progress-list" aria-label="Progress">
      {names.map((name, index) => (
        <li key={name} className={index < now ? "done" : index === now ? "now" : ""} aria-current={index === now ? "step" : undefined}>
          <i aria-hidden /> {name}
        </li>
      ))}
    </ol>
  );
}

export function Spent({ usage }: { usage: Task["usage"] }) {
  const scripted = useDemo()?.scripted;
  return (
    <p className="small muted num">
      {plural(usage.model_calls, "call")} · {count(usage.input_tokens + usage.output_tokens)} tokens ·{" "}
      {usage.cost_is_complete ? "" : "at least "}
      {money(usage.cost_usd)}{scripted && " simulated"}
    </p>
  );
}

/** Stands beside every button that would spend money. It says that it is free
 * only if the backend itself said that its replies are scripted.
 */
export function PaidNote({ limits, model, children }: {
  limits?: { max_calls: number; max_total_tokens: number }; model?: string; children?: React.ReactNode;
}) {
  const server = useServer();
  const scripted = useDemo()?.scripted;
  if (!limits || !server) return <p className="small muted">Costs money. The limit is not known yet.</p>;
  const most = `up to ${plural(limits.max_calls, "call")} to ${model ?? server.design_model} and about ${count(limits.max_total_tokens)} tokens`;
  return (
    <p className="small muted">
      {scripted ? `Free in this demo: replies are scripted. With Claude: ${most}.` : `Costs money: ${most}.`} {children}
    </p>
  );
}
