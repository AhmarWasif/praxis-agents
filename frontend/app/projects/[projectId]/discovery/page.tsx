"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { BriefDocument, citations, mustAnswer, openQuestions } from "@/components/brief";
import { Decide, type Asking } from "@/components/decide";
import { Guide } from "@/components/demo";
import { Sources } from "@/components/documents";
import { Icon } from "@/components/icons";
import { PageHead, useProjects, useServer } from "@/components/shell";
import { isActive, PaidNote, TaskStatus } from "@/components/task";
import { Button, Empty, Loading, Note, Pill, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { moment, plural } from "@/lib/format";
import { useResource } from "@/lib/use-resource";

type Project = Schemas["ProjectView"];
type Briefs = Schemas["BriefList"];
type Brief = Schemas["BriefView"];

export default function Discovery() {
  const { projectId } = useParams<{ projectId: string }>();
  const project = useResource<Project>(`/projects/${projectId}`);
  const briefs = useResource<Briefs>(`/projects/${projectId}/briefs`);
  const latest = briefs.data?.briefs.at(-1);
  const brief = useResource<Brief>(latest ? `/briefs/${latest.id}` : null);
  const listed = useProjects();
  const [asking, setAsking] = useState<Asking | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const [section, setSection] = useState<string | null>(null);
  const [lit, setLit] = useState<string | null>(null);
  useEffect(() => {
    // A policy in Agent Studio links to its source.
    const wanted = decodeURIComponent(location.hash.slice(1));
    if (/^D\d+-S\d+$/.test(wanted)) setSection(wanted);
  }, []);

  const { reload: reloadProject } = project;
  const { reload: reloadBriefs } = briefs;
  const { reload: reloadBrief } = brief;
  const { reload: reloadList } = listed;
  const refresh = useCallback(async () => {
    await Promise.all([reloadProject(), reloadBriefs(), reloadBrief(), reloadList()]);
  }, [reloadProject, reloadBriefs, reloadBrief, reloadList]);
  const view = brief.data;
  const cited = useMemo(() => (view?.state === "current" ? citations(view) : new Map()), [view]);

  if (!project.data || !briefs.data) return <><PageHead title="Discovery" /><Loading error={project.error ?? briefs.error} /></>;
  const { data } = project;
  const task = briefs.data.last_task;
  const working = !!task && isActive(task.status);
  // While a confirmed brief is worked with, it stays in view.
  const extracting = working && !view?.confirmation_valid;
  const used = data.sources?.document_ids ?? [];
  const editable = view?.state === "current" && !working;
  const documentOf = (id: string | null) => used[Number(/^D(\d+)-/.exec(id ?? "")?.[1]) - 1];
  const shown = picked ?? documentOf(section) ?? used[0] ?? data.documents[0]?.id ?? null;

  function cite(id: string) {
    setLit(id);
    document.getElementById(id)?.scrollIntoView({ block: "center" });
  }

  return (
    <>
      <PageHead title="Discovery"><p className="wrap-any">{data.objective}</p></PageHead>
      {!view ? (
        <Guide step={1}>The triage procedure is loaded on the left. Extract its requirements.</Guide>
      ) : view.confirmation_valid ? (
        <Guide step={2}>The brief is confirmed. Continue to Agent Studio.</Guide>
      ) : (
        <Guide step={2}>Select a source tag to see where a requirement comes from. Answer the open question, then confirm the brief.</Guide>
      )}
      <div className="bench">
        <Sources
          project={data}
          shown={shown}
          section={section}
          cited={cited}
          onShow={(id) => { setPicked(id); setSection(null); }}
          onChange={refresh}
          onCite={cite}
        />
        <div className="stack" style={{ "--gap": "20px" } as React.CSSProperties}>
          <Problem error={project.error ?? briefs.error ?? brief.error} />
          {(extracting || !latest) ? (
            <Extract data={data} list={briefs.data} view={view} onChange={refresh} />
          ) : !view ? (
            <Loading error={null} />
          ) : (
            <>
              {view.state === "sources_changed" && (
                <Note tone="bad" title="The documents changed after this brief">
                  It can no longer be changed or confirmed. Extract a new one to go on.
                </Note>
              )}
              <BriefDocument
                view={view}
                section={section}
                lit={lit}
                onAsk={editable ? setAsking : null}
                onSource={view.state === "current" ? (id) => { setPicked(null); setSection(id); } : null}
              />
              <Confirm view={view} working={working} onDone={refresh} />
              <Extract data={data} list={briefs.data} view={view} onChange={refresh} />
            </>
          )}
        </div>
      </div>
      {asking && view && (
        <Decide view={view} asking={asking} open={openQuestions(view)} onClose={() => setAsking(null)} onDone={refresh} />
      )}
    </>
  );
}

function Extract({ data, list, view, onChange }: {
  data: Project; list: Briefs; view: Brief | null; onChange: () => Promise<void>;
}) {
  const server = useServer();
  const [discard, setDiscard] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const task = list.last_task;
  const again = list.briefs.length > 0;
  const decisions = view?.brief.decisions.length ?? 0;
  const working = !!task && isActive(task.status);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      await post(`/projects/${data.id}/briefs`, {
        sources_revision: data.sources!.revision,
        last_task_id: task?.id ?? null,
        discard_decisions: discard,
      });
      setDiscard(false);
    } catch (problem) {
      setError(problem);
    } finally {
      await onChange();
      setBusy(false);
    }
  }

  const status = task && <TaskStatus key={task.id} id={task.id} onEnd={onChange} large />;
  const button = (
    <Button kind={again ? undefined : "design"} disabled={busy || !server || !data.sources || (decisions > 0 && !discard)} onClick={start}>
      {busy ? "Starting…" : again ? "Extract a new brief" : "Extract requirements"}
    </Button>
  );
  if (working) {
    return (
      <section className="panel" aria-label="Extraction">
        <div className="panel-body">{status}</div>
        {!view?.confirmation_valid && <div className="skeleton" aria-hidden><i /><i /><i /></div>}
      </section>
    );
  }
  if (!again) {
    return (
      <>
        {data.sources ? (
          <Empty icon="discovery" title="Ready to extract requirements" action={<>{button}<PaidNote limits={server?.brief_limits} /></>}>
            You get the steps, the rules with their exact quotes, what the workflow needs from outside, and the questions
            the documents leave open.
          </Empty>
        ) : (
          <Empty icon="discovery" title="Add your process documents first">Requirements appear here, each linked to its source.</Empty>
        )}
        {task && <section className="panel panel-body">{status}</section>}
        <Problem error={error} />
      </>
    );
  }
  return (
    <details className="panel" open={view?.state !== "current" || undefined}>
      <summary className="panel-body">Extraction details</summary>
      <div className="panel-body stack">
        {status}
        {decisions > 0 && (
          <label className="check small">
            <input type="checkbox" checked={discard} onChange={(e) => setDiscard(e.target.checked)} />
            <span>Start over without my {plural(decisions, "decision")} on the current brief</span>
          </label>
        )}
        <div className="row">{button}</div>
        <PaidNote limits={server?.brief_limits} />
        <Problem error={error} />
      </div>
    </details>
  );
}

/** Stays in view: what is still missing, and the confirmation itself. */
function Confirm({ view, working, onDone }: { view: Brief; working: boolean; onDone: () => Promise<void> }) {
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const blocking = openQuestions(view).filter(mustAnswer).length;

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await post(`/briefs/${view.id}/confirm`, { expected_sha256: view.sha256 });
    } catch (problem) {
      setError(problem);
    } finally {
      await onDone();
      setBusy(false);
    }
  }

  if (view.state !== "current" && !view.confirmation_valid) return null;
  return (
    <section className="confirm-bar" aria-label="Brief confirmation" id="blocking">
      <div className="stack tight">
        <span className="row">
          <strong>Brief {view.number}</strong>
          {view.confirmation_valid ? <Pill tone="good">Confirmed</Pill> : <Pill>Not confirmed</Pill>}
          <span className="mono muted" title="The exact text you are confirming">sha256 {view.sha256.slice(0, 12)}</span>
        </span>
        <span className="small muted">
          {view.confirmation_valid
            ? `Confirmed on ${moment(view.confirmed_at!)}. A further decision makes a new, unconfirmed brief.`
            : blocking > 0
              ? `${plural(blocking, "question")} must be answered first.`
              : view.blockers.length > 0
                ? `Blocked: ${view.blockers.map((b) => words(b.code).toLowerCase()).join(", ")}.`
                : "The design is built from this brief and nothing else. Confirming permits no action."}
        </span>
        <Problem error={error} />
      </div>
      {view.confirmation_valid ? (
        <Link prefetch={false} className="btn design" href={`/projects/${view.project_id}/studio`}>Go to Agent Studio <Icon name="arrow" size={16} /></Link>
      ) : (
        <Button kind="design" disabled={busy || working || view.blockers.length > 0} onClick={confirm}>
          {busy ? "Confirming…" : "Confirm brief"}
        </Button>
      )}
    </section>
  );
}
