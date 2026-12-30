"use client";

import { useState } from "react";
import { useServer } from "@/components/shell";
import { PaidNote } from "@/components/task";
import { Canvas } from "@/components/canvas";
import { Button, Note, Panel, Pill, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { plural } from "@/lib/format";
import { roleName } from "@/lib/names";

type Version = Schemas["VersionView"];
type Proposal = Schemas["WorkflowProposal-Output"];
type Role = Proposal["roles"][number];
type Need = Proposal["needs"][number];
type Check = Schemas["EditCheck"];
type Limits = Schemas["ExecutionLimits"];
type Answer = Schemas["FindingAnswer"];

const LIMITS: [keyof Limits, string][] = [
  ["max_steps", "Steps"],
  ["max_model_calls", "Model calls"],
  ["max_tool_calls", "Tool calls"],
  ["max_total_tokens", "Tokens"],
  ["max_duration_seconds", "Seconds"],
];

/** The owner's own change. Code checks it for free; then a fresh review, which
 * costs money, makes a new version that nobody has approved yet.
 */
export function DesignEditor({ version, brief, lastTaskId, openQuestionIds, onClose, onSent }: {
  version: Version;
  brief: Schemas["BriefView"];
  lastTaskId: string;
  openQuestionIds: string[];
  onClose: () => void;
  onSent: () => Promise<void>;
}) {
  const server = useServer();
  const [proposal, setProposal] = useState<Proposal>(version.proposal);
  const [limits, setLimits] = useState<Limits | null>(version.owner_limits);
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [check, setCheck] = useState<Check | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState("");

  function change(next: () => void) {
    next();
    setCheck(null); // what was checked is no longer what would be sent
  }
  const setRole = (index: number, part: Partial<Role>) =>
    change(() => setProposal({ ...proposal, roles: proposal.roles.map((r, i) => (i === index ? { ...r, ...part } : r)) }));
  const setNeed = (index: number, part: Partial<Need>) =>
    change(() => setProposal({ ...proposal, needs: proposal.needs.map((n, i) => (i === index ? { ...n, ...part } : n)) }));

  async function send(to: "check" | "review") {
    setBusy(to);
    setError(null);
    const body = {
      expected_draft_sha256: version.draft_sha256,
      brief_id: brief.id,
      expected_brief_sha256: brief.sha256,
      last_task_id: lastTaskId,
      acknowledged_question_ids: openQuestionIds,
      proposal: {
        ...proposal,
        roles: proposal.roles.map((role) => ({
          ...role,
          responsibilities: role.responsibilities.filter((line) => line.trim()),
        })),
      },
      limits,
      answers: Object.values(answers).filter((a) => a.reason.trim() && a.decisions.length),
    };
    const path = `/workflow-versions/${version.id}/edits`;
    try {
      if (to === "check") setCheck(await post<Check>(`${path}/check`, body));
      else {
        await post(path, body);
        await onSent();
        return;
      }
    } catch (problem) {
      setCheck(null);
      setError(problem);
    }
    setBusy("");
  }

  const tools = server?.tools ?? [];
  const earlier = check?.earlier_findings ?? version.earlier_findings;
  const lines = (text: string) => text.split("\n");
  return (
    <div className="stack">
      <Panel title={`Edit version ${version.number}`} side={<Button small kind="quiet" onClick={onClose}>Discard changes</Button>}>
        {proposal.roles.map((role, index) => (
          <fieldset key={role.id} className="panel-body edit-role">
            <legend>{roleName(role.id)}</legend>
            <label className="field">
              <span>Goal</span>
              <textarea className="input" rows={2} value={role.goal} onChange={(e) => setRole(index, { goal: e.target.value })} />
            </label>
            <label className="field">
              <span>Responsibilities, one per line</span>
              <textarea className="input" rows={3} value={role.responsibilities.join("\n")} onChange={(e) => setRole(index, { responsibilities: lines(e.target.value) })} />
            </label>
            <label className="field wide">
              <span>Instructions</span>
              <textarea className="input" rows={6} value={role.instructions} onChange={(e) => setRole(index, { instructions: e.target.value })} />
            </label>
            <Choices
              title="Tools"
              all={tools.map((t) => ({ id: t.id, text: t.effect === "write" ? `${t.id} (asks you first)` : t.id }))}
              chosen={role.tools}
              onChange={(chosen) => setRole(index, { tools: chosen })}
            />
            <Choices
              title="Policies"
              all={brief.brief.requirements.map((r) => ({ id: r.id, text: `${r.id} ${r.statement}` }))}
              chosen={role.requirement_ids}
              onChange={(chosen) => setRole(index, { requirement_ids: chosen })}
            />
          </fieldset>
        ))}
      </Panel>
      <Panel title="How each need is met">
        {proposal.needs.map((need, index) => {
          const about = brief.brief.needs.find((n) => n.id === need.need_id);
          return (
            <fieldset key={need.need_id} className="panel-body edit-role">
              <legend className="plain">{need.need_id} {about?.description ?? "No longer in the brief"}</legend>
              <label className="field">
                <span>Met by</span>
                <select
                  className="input"
                  value={need.decision}
                  onChange={(e) => {
                    const decision = e.target.value as Need["decision"];
                    setNeed(index, { decision, tools: decision === "tool" ? need.tools : [], input_fields: decision === "task_input" ? need.input_fields : [] });
                  }}
                >
                  <option value="tool">A tool</option>
                  <option value="task_input">What is given at the start</option>
                  <option value="recommend_only">A person, after a recommendation</option>
                  <option value="unsupported">Nothing yet (blocks the design)</option>
                </select>
              </label>
              <label className="field">
                <span>Reason</span>
                <input className="input" value={need.reason} onChange={(e) => setNeed(index, { reason: e.target.value })} />
              </label>
              {need.decision === "tool" && (
                <Choices title="Tools" all={tools.map((t) => ({ id: t.id, text: t.id }))} chosen={need.tools} onChange={(chosen) => setNeed(index, { tools: chosen })} />
              )}
              {need.decision === "task_input" && (
                <Choices title="Fields" all={proposal.input_fields.map((f) => ({ id: f.name, text: f.name }))} chosen={need.input_fields} onChange={(chosen) => setNeed(index, { input_fields: chosen })} />
              )}
            </fieldset>
          );
        })}
      </Panel>
      <Panel title="Execution limits">
        <div className="panel-body stack">
          <label className="check">
            <input type="checkbox" checked={!limits} onChange={(e) => change(() => setLimits(e.target.checked ? null : version.workflow.limits))} />
            Let Praxis calculate them from the design
          </label>
          {limits && (
            <div className="limits">
              {LIMITS.map(([name, label]) => (
                <label key={name} className="field">
                  <span>{label}</span>
                  <input className="input num" type="number" min={1} max={server?.caps[name]} value={limits[name] || ""} onChange={(e) => change(() => setLimits({ ...limits, [name]: Number(e.target.value) }))} />
                  <small>at most {server?.caps[name].toLocaleString("en-US")}</small>
                </label>
              ))}
            </div>
          )}
        </div>
      </Panel>
      {earlier.length > 0 && (
        <Panel title="Objections from before the current brief">
          {earlier.map(({ ref, finding, settled }) => {
            const answer = answers[ref] ?? { finding: ref, reason: "", decisions: [], requirement_ids: [], need_ids: [], design_quotes: [] };
            const set = (part: Partial<Answer>) => change(() => setAnswers({ ...answers, [ref]: { ...answer, ...part } }));
            return (
              <fieldset key={ref} className="panel-body edit-role">
                <legend>{ref} {settled && <Pill tone="good">Settled</Pill>}</legend>
                <p className="plain wide">{finding.reason}</p>
                <Choices
                  title="Settled by your decision"
                  all={brief.brief.decisions.map((d, i) => ({ id: String(i + 1), text: d.text }))}
                  chosen={answer.decisions.map(String)}
                  onChange={(chosen) => set({ decisions: chosen.map(Number) })}
                />
                <label className="field">
                  <span>Why that settles it</span>
                  <textarea className="input" rows={2} value={answer.reason} onChange={(e) => set({ reason: e.target.value })} />
                </label>
              </fieldset>
            );
          })}
        </Panel>
      )}
      {check && (
        <Panel title="What this edit gives" side={check.known_blockers.length ? <Pill tone="bad">Would be blocked</Pill> : <Pill tone="good">Passes the checks</Pill>}>
          <Canvas workflow={check.workflow} />
          <div className="panel-body stack">
            {check.known_blockers.map((b, i) => <Note key={i} tone="warn" title={words(b.kind)}>{b.ref}: {b.message}</Note>)}
            {check.write_requests.length > 0 && <p>It could ask you to: {check.write_requests.map((w) => w.description).join(" ")}</p>}
            {check.needs_acceptance.length > 0 && <p>Left to a person: {check.needs_acceptance.map((g) => g.description).join(" ")}</p>}
            {check.asked_again.length > 0 && <p>The Reviewer is asked again about {check.asked_again.join(", ")}.</p>}
          </div>
        </Panel>
      )}
      <div className="panel panel-body stack">
        <Problem error={error} />
        <div className="row">
          <Button kind={check ? undefined : "primary"} disabled={!!busy} onClick={() => send("check")}>
            {busy === "check" ? "Checking…" : "Check for free"}
          </Button>
          <Button kind="design" disabled={!!busy || !check} onClick={() => send("review")}>
            {busy === "review" ? "Sending…" : "Send for review"}
          </Button>
          {!check && <span className="small muted">Check it first. The review makes version {version.number + 1}, not yet approved.</span>}
        </div>
        {/* An edit is reviewed once: the same limit as for extracting a brief. */}
        <PaidNote limits={server?.brief_limits} />
        {openQuestionIds.length > 0 && <p className="small muted">{plural(openQuestionIds.length, "question")} of the brief stay open.</p>}
      </div>
    </div>
  );
}

function Choices({ title, all, chosen, onChange }: {
  title: string; all: { id: string; text: string }[]; chosen: string[]; onChange: (ids: string[]) => void;
}) {
  // What is chosen but no longer offered must stay visible, to be removed.
  const gone = chosen.filter((id) => !all.some((item) => item.id === id)).map((id) => ({ id, text: `${id} (not available)` }));
  return (
    <div className="field" role="group" aria-label={title}>
      <span>{title}</span>
      {[...all, ...gone].map((item) => (
        <label key={item.id} className="check small">
          <input
            type="checkbox"
            checked={chosen.includes(item.id)}
            onChange={(e) => onChange(e.target.checked ? [...chosen, item.id] : chosen.filter((id) => id !== item.id))}
          />
          <span className="wrap-any">{item.text}</span>
        </label>
      ))}
    </div>
  );
}
