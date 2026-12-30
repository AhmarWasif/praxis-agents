"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useState } from "react";
import { openQuestions } from "@/components/brief";
import { Canvas } from "@/components/canvas";
import { Guide } from "@/components/demo";
import { DesignApproval } from "@/components/design-approval";
import { DesignEditor } from "@/components/design-editor";
import { Icon } from "@/components/icons";
import { Inspector } from "@/components/inspector";
import { PageHead, useProjects, useServer } from "@/components/shell";
import { isActive, PaidNote, TaskStatus } from "@/components/task";
import { Button, Empty, Loading, Note, Panel, Pill, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { count, plural, seconds } from "@/lib/format";
import { INPUT, OUTPUT } from "@/lib/graph";
import { useResource } from "@/lib/use-resource";

type Versions = Schemas["VersionList"];
type Version = Schemas["VersionView"];
type Briefs = Schemas["BriefList"];
type Brief = Schemas["BriefView"];

const READY = {
  ready_for_owner_review: { text: "Ready for review", tone: "design" },
  blocked: { text: "Blocked", tone: "bad" },
  unreviewed: { text: "Not reviewed", tone: "" },
} as const;

export default function Studio() {
  const { projectId } = useParams<{ projectId: string }>();
  const versions = useResource<Versions>(`/projects/${projectId}/workflow-versions`);
  const briefs = useResource<Briefs>(`/projects/${projectId}/briefs`);
  const latestBrief = briefs.data?.briefs.at(-1);
  const brief = useResource<Brief>(latestBrief ? `/briefs/${latestBrief.id}` : null);
  const [picked, setPicked] = useState<string | null>(null);
  const latest = versions.data?.versions.at(-1);
  const shownId = picked ?? latest?.id;
  const version = useResource<Version>(shownId ? `/workflow-versions/${shownId}` : null);
  const [node, setNode] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  const { reload: reloadVersions } = versions;
  const { reload: reloadBriefs } = briefs;
  const { reload: reloadBrief } = brief;
  const { reload: reloadVersion } = version;
  const { reload: reloadList } = useProjects();
  const refresh = useCallback(async () => {
    await Promise.all([reloadVersions(), reloadBriefs(), reloadBrief(), reloadVersion(), reloadList()]);
  }, [reloadVersions, reloadBriefs, reloadBrief, reloadVersion, reloadList]);
  const ended = useCallback(() => {
    setPicked(null);
    void refresh();
  }, [refresh]);

  if (!versions.data || !briefs.data) return <><PageHead title="Agent Studio" /><Loading error={versions.error ?? briefs.error} /></>;
  const task = briefs.data.last_task;
  const working = !!task && isActive(task.status);
  const confirmed = brief.data?.confirmation_valid ? brief.data : null;
  const view = version.data;
  const isLatest = view?.id === latest?.id;
  const known = view && (node === INPUT || node === OUTPUT || view.workflow.roles.some((r) => r.id === node));
  const selected = known ? node! : view?.workflow.roles[0]?.id;
  const canEdit = !!view && isLatest && !!confirmed && !working;

  const picker = !editing && view && (
    <div className="row">
      {versions.data.versions.length > 1 ? (
        <span className="switch">
          <select aria-label="Shown version" value={shownId} onChange={(e) => setPicked(e.target.value)}>
            {versions.data.versions.toReversed().map((v) => (
              <option key={v.id} value={v.id}>
                Version {v.number}{v.approved_at ? ", approved" : ""}{v.based_on_version_id ? ", your edit" : ""}
              </option>
            ))}
          </select>
          <Icon name="chevron" size={16} />
        </span>
      ) : <Pill>Version {view.number}</Pill>}
      <Pill tone={view.approved_at ? "good" : READY[view.readiness].tone}>
        {view.approved_at ? "Approved" : READY[view.readiness].text}
      </Pill>
    </div>
  );
  const request = <RequestDesign brief={confirmed} task={task} again={!!latest} onChange={refresh} onEnd={ended} />;

  return (
    <>
      <PageHead title="Agent Studio" side={picker}>
        <p>{editing ? "Your changes become a new version, which needs its own review and approval." : !view ? "Review the workflow before you approve it."
          : `${view.workflow.orchestration.pattern === "sequential" ? "A sequence of agents" : "A coordinator and its specialists"}. Review the workflow before you approve it.`}</p>
      </PageHead>
      {!latest ? (
        <Guide step={3}>Have the agent team designed from the brief you confirmed.</Guide>
      ) : view?.approved_at ? (
        <Guide step={4}>The design is approved. Go to Execution to start a run.</Guide>
      ) : view && (
        <Guide step={4}>Select agents on the canvas to inspect them. Then allow both requests on the right and approve the design.</Guide>
      )}
      <Problem error={version.error ?? brief.error} />
      {editing && view && confirmed && task ? (
        <DesignEditor
          key={view.id}
          version={view}
          brief={confirmed}
          lastTaskId={task.id}
          openQuestionIds={openQuestions(confirmed).map((q) => q.id)}
          onClose={() => setEditing(false)}
          onSent={async () => {
            setEditing(false);
            await refresh();
          }}
        />
      ) : !latest ? (
        confirmed || working ? request : (
          <Empty icon="studio" title="Confirm the brief first" action={<Link prefetch={false} className="btn design" href={`/projects/${projectId}/discovery`}>Go to Discovery</Link>}>
            A design is only ever built from a brief you have confirmed.
          </Empty>
        )
      ) : !view || !selected ? !version.error && <Loading /> : (
        <div className="studio">
          <div className="stack" style={{ "--gap": "20px" } as React.CSSProperties}>
            {!isLatest && <Note tone="warn" title="This is an earlier version">Only the latest one can be changed or approved.{view.approved_at && !view.runs_refused && " This one still runs until you approve a newer one."}</Note>}
            <Panel>
              <Canvas key={view.id} workflow={view.workflow} selected={selected} onSelect={setNode} />
            </Panel>
            <Inspector workflow={view.workflow} selected={selected} projectId={projectId} />
          </div>
          <div className="stack side" style={{ "--gap": "20px" } as React.CSSProperties}>
            {working && request}
            <DesignApproval key={view.id} version={view} latest={isLatest && !working} onDone={refresh} />
            {canEdit && (
              <Button onClick={() => { setPicked(null); setEditing(true); }}><Icon name="edit" size={16} /> Edit this design</Button>
            )}
            <Findings version={view} />
            <Rationale version={view} />
            {!working && request}
          </div>
        </div>
      )}
    </>
  );
}

function RequestDesign({ brief, task, again, onChange, onEnd }: {
  brief: Brief | null; task: Briefs["last_task"]; again: boolean; onChange: () => Promise<void>; onEnd: () => void;
}) {
  const server = useServer();
  const [accepted, setAccepted] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const open = brief ? openQuestions(brief) : [];
  const working = !!task && isActive(task.status);
  if (!task) return null;

  async function start() {
    setBusy(true);
    setError(null);
    try {
      await post(`/briefs/${brief!.id}/designs`, {
        expected_sha256: brief!.sha256,
        last_task_id: task!.id,
        acknowledged_question_ids: open.map((q) => q.id),
      });
    } catch (problem) {
      setError(problem);
    } finally {
      await onChange();
      setBusy(false);
    }
  }

  const status = <TaskStatus key={task.id} id={task.id} onEnd={onEnd} large />;
  const accept = open.length > 0 && (
    <label className="check small">
      <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
      <span>Leave {plural(open.length, "question")} open: <span className="plain">{open.map((q) => q.question).join(" ")}</span></span>
    </label>
  );
  const button = (
    <Button kind={again ? undefined : "design"} disabled={busy || !server || (open.length > 0 && !accepted)} onClick={start}>
      {busy ? "Starting…" : again ? "Make a new design" : "Design the workflow"}
    </Button>
  );
  if (working) return <section className="panel panel-body" aria-label="Design work">{status}</section>;
  if (!again) {
    return (
      <div className="stack">
        <Empty icon="studio" title="Ready to design the workflow" action={<>{accept}{button}<PaidNote limits={server?.design_limits} /></>}>
          An Architect drafts the agent team, code checks it against your requirements and tools, and a Reviewer looks for
          what was missed.
        </Empty>
        <Problem error={error} />
        {/* After a failed design, the reason. A finished extraction is no news here. */}
        {task.status !== "succeeded" && <section className="panel panel-body">{status}</section>}
      </div>
    );
  }
  return (
    <details className="panel">
      <summary className="panel-body">Design again</summary>
      <div className="panel-body stack">
        {status}
        {brief ? <>{accept}{button}<PaidNote limits={server?.design_limits} /></> : (
          <p className="small muted">The brief changed. Confirm it before you design again.</p>
        )}
        <Problem error={error} />
      </div>
    </details>
  );
}

function Findings({ version }: { version: Version }) {
  const { blockers, advice, claimed_resolutions: resolved, earlier_findings: earlier, settled_needs: needs } = version;
  if (!blockers.length && !advice.length && !resolved.length && !earlier.length && !needs.length && version.readiness !== "unreviewed") return null;
  const Row = ({ tone, tag, children }: { tone: "good" | "bad" | ""; tag: string; children: React.ReactNode }) => (
    <div className="panel-body stack tight"><span><Pill tone={tone}>{tag}</Pill></span>{children}</div>
  );
  return (
    <Panel title="Review" side={<span className="small muted">{words(version.stopped)}</span>}>
      {version.readiness === "unreviewed" && <p className="panel-body">No review was completed, so this version cannot be approved.</p>}
      {blockers.map((b, index) => (
        <Row key={index} tone="bad" tag="Blocks approval">
          <span className="plain">{b.message}</span>
          <span className="small muted">{words(b.kind)} {b.ref} · {b.fixed_by === "owner" ? "you decide" : "the design must change"}</span>
        </Row>
      ))}
      {advice.map((f) => (
        <Row key={f.id} tone="" tag="Advice">
          <span className="plain">{f.reason}</span>
          <span className="small muted">{words(f.category)}{f.role_ids.length > 0 && ` · ${f.role_ids.join(", ")}`}</span>
        </Row>
      ))}
      {resolved.map((r, index) => (
        <Row key={index} tone="good" tag="Changed">
          <span className="plain">{r.finding.reason}</span>
          <span className="small muted plain">The Reviewer: {r.reason}</span>
        </Row>
      ))}
      {earlier.map((c) => (
        <Row key={c.ref} tone={c.settled ? "good" : "bad"} tag={c.settled ? "Settled" : "Open"}>
          <span className="plain">{c.finding.reason}</span>
          {c.answer && <span className="small muted plain">You: {c.answer.reason}</span>}
        </Row>
      ))}
      {needs.map((n) => (
        <Row key={n.need_id} tone="good" tag="Settled">
          <span className="plain">{n.description} ({words(n.how).toLowerCase()})</span>
        </Row>
      ))}
    </Panel>
  );
}

function Rationale({ version }: { version: Version }) {
  const { limits } = version.workflow;
  return (
    <Panel title="Rationale and limits">
      <div className="panel-body stack">
        <p className="plain">{version.proposal.rationale}</p>
        <dl className="facts">
          <dt>Steps</dt><dd>{limits.max_steps}</dd>
          <dt>Model calls</dt><dd>{limits.max_model_calls}</dd>
          <dt>Tool calls</dt><dd>{limits.max_tool_calls}</dd>
          <dt>Tokens</dt><dd>{count(limits.max_total_tokens)}</dd>
          <dt>Working time</dt><dd>{seconds(limits.max_duration_seconds)}</dd>
        </dl>
        {version.scope_decisions.map((s) => (
          <p key={s.need.id} className="plain small muted">Out of scope by your decision: {s.need.description} “{s.decision}”</p>
        ))}
        {version.notes.length > 0 && (
          <details>
            <summary>{plural(version.notes.length, "point")} to check yourself</summary>
            <ul className="stack small" style={{ marginTop: 10 }}>
              {version.notes.map((note, i) => <li key={i} className="plain">{note.subject}: {note.message}</li>)}
            </ul>
          </details>
        )}
      </div>
    </Panel>
  );
}
