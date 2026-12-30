"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ActionApproval, DecidedAction, UncertainWrite } from "@/components/action-approval";
import { Canvas } from "@/components/canvas";
import { Guide } from "@/components/demo";
import { Icon } from "@/components/icons";
import { isMoving, isOver, RunStatus } from "@/components/run-status";
import { PageHead, useDemo, useProjects } from "@/components/shell";
import { Trace } from "@/components/trace";
import { Button, Data, Loading, Note, Outside, Panel, Problem } from "@/components/ui";
import type { Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { count, moment, money, seconds } from "@/lib/format";
import { travelled } from "@/lib/graph";
import { roleName } from "@/lib/names";
import { activity, timeline } from "@/lib/timeline";
import { useResource } from "@/lib/use-resource";

type Run = Schemas["RunView"];

export default function RunPage() {
  const { projectId, runId } = useParams<{ projectId: string; runId: string }>();
  const run = useResource<Run>(`/runs/${runId}`, ({ status }) => (isMoving(status) ? 1_200 : isOver(status) ? 0 : 4_000));
  const events = useResource<Schemas["EventList"]>(`/runs/${runId}/events`);
  const trace = useResource<Schemas["TraceView"]>(`/runs/${runId}/trace`);
  const approvals = useResource<Schemas["ApprovalList"]>(`/runs/${runId}/approvals`);
  const { reload: reloadProjects } = useProjects();
  const { reload: reloadRun } = run;
  const { reload: reloadEvents } = events;
  const { reload: reloadTrace } = trace;
  const { reload: reloadApprovals } = approvals;

  // The run says when it changed; the rest is read again only then.
  const updated = run.data?.updated_at;
  const details = useCallback(
    () => Promise.all([reloadEvents(), reloadTrace(), reloadApprovals(), reloadProjects()]),
    [reloadEvents, reloadTrace, reloadApprovals, reloadProjects],
  );
  useEffect(() => {
    if (updated) void details();
  }, [updated, details]);
  const decided = useCallback(async () => {
    await Promise.all([reloadRun(), details()]);
  }, [reloadRun, details]);

  const list = events.data?.events;
  const workflow = trace.data?.workflow;
  const stages = useMemo(() => timeline(list ?? [], trace.data), [list, trace.data]);
  const used = useMemo(() => (workflow && list ? travelled(workflow, list) : undefined), [workflow, list]);
  // What was recorded before this page looked is not shown as if it happened now.
  const [seen, setSeen] = useState<number | null>(null);
  if (list && seen === null) setSeen(list.at(-1)?.sequence ?? 0);
  const fresh = useMemo(
    () => new Map([...(used ?? [])].filter(([, sequence]) => seen !== null && sequence > seen)),
    [used, seen],
  );
  const [node, setNode] = useState<string | null>(null);
  const scripted = useDemo()?.scripted;

  const title = `Run ${runId.slice(0, 8)}`;
  if (!run.data) return <><PageHead title={title} /><Loading error={run.error} /></>;
  const { data } = run;
  const writes = approvals.data?.approvals ?? [];
  const pending = writes.filter((a) => a.status === "pending" && data.status === "awaiting_approval");
  const others = writes.filter((a) => !pending.includes(a));
  const unknown = data.status === "interrupted" && writes.some((a) => a.outcome === "uncertain" || a.outcome === "sending");
  const agent = workflow?.roles.find((r) => r.id === node)?.id;
  const shown = agent ? stages.filter((stage) => stage.role === agent) : stages;

  return (
    <>
      <PageHead
        title={<span className="row">{title} <RunStatus status={data.status} /></span>}
        side={<Link prefetch={false} href={`/projects/${projectId}/runs`} className="btn small">All runs</Link>}
      >
        <p>Started {moment(data.created_at)} · {scripted ? "scripted replies" : data.model} · {data.tool_mode === "live" ? "reads real issues" : "sandbox"}</p>
      </PageHead>
      {pending.length > 0 ? (
        <Guide step={6}>The run has stopped before a write. Read exactly what would be written, then approve or reject it.</Guide>
      ) : data.status === "succeeded" ? (
        <Guide step={6}>Done. Open tool calls and handoffs in the trace, or run the ticket that claims it is already approved.</Guide>
      ) : isMoving(data.status) && (
        <Guide step={5}>Follow the agents as they work. The run stops by itself when one of them asks to write.</Guide>
      )}
      <Meters run={data} limits={workflow?.limits} />
      <div className="stack" style={{ "--gap": "20px" } as React.CSSProperties}>
        <Problem error={run.error ?? events.error ?? trace.error ?? approvals.error} />
        {unknown ? <UncertainWrite /> : data.status === "interrupted" && (
          <Note tone="bad" title="This run was interrupted">
            An operator decides whether it goes on, with the recovery command in backend/README.md.
          </Note>
        )}
        {data.failure && (
          <Note tone="bad" title="This run failed">
            {data.failure.message}
            {data.failure.limit && ` (${words(data.failure.limit).toLowerCase()})`}
            {data.failure.rejection_code && ` (${words(data.failure.rejection_code).toLowerCase()})`}.
          </Note>
        )}
        <div className="command">
          <div className="stack" style={{ "--gap": "20px" } as React.CSSProperties}>
            {workflow ? (
              <Panel>
                <Canvas
                  workflow={workflow}
                  activity={activity(data, list ?? [], workflow.roles.map((r) => r.id), "coordinator" in workflow.orchestration ? workflow.orchestration.coordinator : undefined)}
                  used={used}
                  fresh={fresh}
                  selected={agent}
                  onSelect={(id) => setNode(id === node ? null : id)}
                />
              </Panel>
            ) : !trace.error && <Loading />}
            {workflow && (
              <Panel
                title="Execution trace"
                side={agent && <Button small onClick={() => setNode(null)}>{roleName(agent)} only <Icon name="close" size={14} /></Button>}
              >
                {shown.length ? <Trace stages={shown} /> : <p className="panel-body muted">Nothing recorded yet.</p>}
              </Panel>
            )}
          </div>
          <div className={`stack side ${pending.length || data.result ? "" : "after"}`} style={{ "--gap": "20px" } as React.CSSProperties}>
            {pending.map((approval) => <ActionApproval key={approval.action_id} approval={approval} onDone={decided} />)}
            {data.result && (
              <section className="outcome" aria-label="Workflow output">
                <header><Icon name="check" size={20} /><h2>Workflow output</h2></header>
                <div className="panel-body">
                  <Outside from="Written by the agents">
                    <p className="plain headline">{data.result.summary}</p>
                    <Data value={data.result.output} />
                  </Outside>
                </div>
              </section>
            )}
            {others.length > 0 && (
              <Panel title="Action decisions">{others.map((a) => <DecidedAction key={a.action_id} approval={a} />)}</Panel>
            )}
            {trace.data && (
              <Panel title="Workflow input">
                <div className="panel-body"><Data value={trace.data.task_input.value} /></div>
              </Panel>
            )}
          </div>
        </div>
      </div>
    </>
  );
}

/** What the run used, each against the limit it cannot pass. */
function Meters({ run, limits }: { run: Run; limits?: Schemas["ExecutionLimits"] }) {
  const scripted = useDemo()?.scripted;
  const { usage } = run;
  const incomplete = usage.unpriced_calls + usage.unmeasured_calls > 0;
  const tokens = usage.input_tokens + usage.output_tokens;
  const rows: [string, string, number, number | undefined, string?][] = [
    ["Steps", count(usage.steps), usage.steps, limits?.max_steps],
    ["Model calls", count(usage.model_calls), usage.model_calls, limits?.max_model_calls],
    ["Tool calls", count(usage.tool_calls), usage.tool_calls, limits?.max_tool_calls],
    ["Tokens", count(tokens), tokens, limits?.max_total_tokens],
    ["Working time", seconds(usage.active_seconds), usage.active_seconds, limits?.max_duration_seconds, " s"],
  ];
  return (
    <dl className="meters">
      <div>
        <dt title="From list prices, not an invoice">{scripted ? "Simulated cost" : "Cost, from list prices"}</dt>
        <dd className="num"><span>{incomplete && "at least "}{money(usage.cost_usd)}</span></dd>
      </div>
      {rows.map(([name, text, value, limit, unit = ""]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd className="num">{text}{limit !== undefined && <small> of {count(limit)}{unit}</small>}</dd>
          {limit !== undefined && <span className="bar" aria-hidden><i style={{ width: `${Math.min(100, (100 * value) / limit)}%` }} /></span>}
        </div>
      ))}
    </dl>
  );
}
