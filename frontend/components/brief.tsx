"use client";

import type { ReactNode } from "react";
import type { Asking } from "@/components/decide";
import type { Citations } from "@/components/documents";
import { Icon } from "@/components/icons";
import { Button, Panel, Pill } from "@/components/ui";
import type { Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { plural } from "@/lib/format";
import { spaced } from "@/lib/names";

type View = Schemas["BriefView"];
type Requirement = Schemas["Requirement"];

export function openQuestions(view: View) {
  const answered = new Set(
    view.brief.decisions.flatMap((d) => [d.question_id, ...(d.also_answers ?? [])]),
  );
  return view.brief.questions.filter((q) => !answered.has(q.id));
}

export const mustAnswer = (q: Schemas["Question"]) => q.blocking || q.kind === "contradiction";

/** Which requirements and needs rest on each section of the documents. */
export function citations(view: View): Citations {
  const map: Citations = new Map();
  const add = (section: string, item: { id: string; quote?: string }) =>
    map.set(section, [...(map.get(section) ?? []), item]);
  for (const rule of view.brief.requirements) {
    for (const source of rule.sources) {
      if (source.kind !== "owner_decision") add(source.section_id, { id: rule.id, quote: source.quote });
    }
  }
  for (const need of view.brief.needs) need.section_ids.forEach((section) => add(section, { id: need.id }));
  return map;
}

/** The brief as a document. ``onAsk`` is null when it can no longer change. */
export function BriefDocument({ view, onAsk, onSource, section, lit }: {
  view: View;
  onAsk: ((asking: Asking) => void) | null;
  onSource: ((sectionId: string) => void) | null;
  section: string | null;
  lit: string | null;
}) {
  const { brief } = view;
  const open = openQuestions(view);
  const answered = brief.questions.filter((q) => !open.includes(q));
  const Ref = ({ id }: { id: string }) =>
    onSource ? (
      <button type="button" className="tag ref" aria-pressed={id === section} onClick={() => onSource(id)} title="Show in the document">{id}</button>
    ) : (
      <span className="tag">{id}</span>
    );
  const act = (label: string, asking: Asking) =>
    onAsk && <Button small kind="quiet" onClick={() => onAsk(asking)}>{label}</Button>;

  return (
    <div className="stack" style={{ "--gap": "20px" } as React.CSSProperties}>
      <nav className="tally" aria-label="In this brief">
        <a href="#requirements"><b>{brief.requirements.length}</b> Requirements</a>
        {open.length > 0 && <a href="#questions" className="open"><b>{open.length}</b> Open {open.length === 1 ? "question" : "questions"}</a>}
        {view.blockers.length > 0 && <a href="#blocking" className="bad"><b>{view.blockers.length}</b> Blocking {view.blockers.length === 1 ? "issue" : "issues"}</a>}
        {brief.decisions.length > 0 && <a href="#decisions"><b>{brief.decisions.length}</b> Your {brief.decisions.length === 1 ? "decision" : "decisions"}</a>}
      </nav>

      {open.length > 0 && (
        <Panel id="questions" title="Open questions">
          {open.map((question) => (
            <div key={question.id} className={`panel-body ask ${mustAnswer(question) ? "blocks" : ""}`}>
              <Icon name="question" size={22} />
              <div className="stack tight">
                <strong className="plain">{question.question}</strong>
                <span className="plain muted">{question.why}</span>
                <span className="row small muted">
                  {question.kind === "contradiction" && <Pill tone="bad">Contradiction</Pill>}
                  {question.blocking ? <Pill tone="bad">Blocks the brief</Pill> : "Can stay open"}
                  {question.requirement_ids.length > 0 && `Affects ${question.requirement_ids.join(", ")}`}
                </span>
              </div>
              {onAsk && <Button kind="design" small onClick={() => onAsk({ kind: "answer", question })}>Answer</Button>}
            </div>
          ))}
        </Panel>
      )}

      <Panel title="Process overview" side={act("Correct", { kind: "summary" })}>
        <div className="panel-body stack">
          <p className="plain prose">{brief.summary}</p>
          <ol className="pipeline">
            {brief.steps.map((step, index) => (
              <li key={index} className={step.kind}>
                <span className="plain">{step.description}</span>
                <span className="row tight small">
                  {step.kind !== "task" && <Pill>{words(step.kind)}</Pill>}
                  {step.section_ids.map((id) => <Ref key={id} id={id} />)}
                </span>
              </li>
            ))}
          </ol>
          <div className="two">
            <Items title="Inputs" items={brief.inputs} />
            <Items title="Outputs" items={brief.outputs} />
          </div>
        </div>
      </Panel>

      <Panel id="requirements" title={`Requirements (${brief.requirements.length})`} side={act("Add a requirement", { kind: "rule" })}>
        {brief.requirements.map((rule) => (
          <Rule key={rule.id} rule={rule} lit={lit === rule.id} reference={(id) => <Ref id={id} />}>
            {act("Edit condition", { kind: "narrow", id: rule.id, text: rule.statement, applicability: rule.applicability })}
            {act("Withdraw", { kind: "withdraw", id: rule.id, text: rule.statement })}
          </Rule>
        ))}
      </Panel>

      <Panel title="External needs" side={act("Add a need", { kind: "need" })}>
        {brief.needs.length === 0 && <p className="panel-body muted">This process needs nothing from outside.</p>}
        {brief.needs.map((need) => (
          <div key={need.id} id={need.id} className={`panel-body item ${lit === need.id ? "lit" : ""}`}>
            <span className="mono">{need.id}</span>
            <div className="stack tight">
              <strong className="plain">{need.description}</strong>
              <span className="row small">
                {need.effect === "write" ? <Pill tone="act">Changes something outside</Pill> : <Pill>Read only</Pill>}
                {need.section_ids.map((id) => <Ref key={id} id={id} />)}
              </span>
            </div>
            <div className="item-actions">{act("Withdraw", { kind: "withdraw", id: need.id, text: need.description })}</div>
          </div>
        ))}
      </Panel>

      {brief.decisions.length > 0 && (
        <Panel id="decisions" title="Your decisions">
          {brief.decisions.map((decision, index) => {
            const about = answered.find((q) => q.id === decision.question_id);
            const changed = [
              ...(decision.withdraws ?? []).map((id) => `${id} withdrawn`),
              ...(decision.applies_when ?? []).map((a) => `${a.requirement_id} narrowed`),
              ...(decision.restores ?? []).map((id) => `${id} restored`),
            ];
            return (
              <div key={index} className="panel-body ask">
                <Icon name="person" size={22} />
                <div className="stack tight">
                  {about && <span className="plain muted">{about.question}</span>}
                  <span className="plain">{decision.text}</span>
                  {changed.length > 0 && <span className="small muted">{changed.join(", ")}</span>}
                </div>
              </div>
            );
          })}
        </Panel>
      )}

      {brief.assumptions.length > 0 && (
        <Panel title="Assumptions">
          <ul className="panel-body bullets">{brief.assumptions.map((text) => <li key={text} className="plain">{text}</li>)}</ul>
        </Panel>
      )}

      {brief.withdrawn_requirements.length + brief.withdrawn_needs.length > 0 && (
        <Panel title="Withdrawn">
          {[
            ...brief.withdrawn_requirements.map((r) => ({ id: r.id, text: r.statement })),
            ...brief.withdrawn_needs.map((n) => ({ id: n.id, text: n.description })),
          ].map((item) => (
            <div key={item.id} className="panel-body item">
              <span className="mono">{item.id}</span>
              <s className="plain muted">{item.text}</s>
              <div className="item-actions">{act("Restore", { kind: "restore", ...item })}</div>
            </div>
          ))}
        </Panel>
      )}
      {view.notes.length > 0 && (
        <details className="panel panel-body">
          <summary>{plural(view.notes.length, "point")} to check yourself</summary>
          <ul className="stack small" style={{ marginTop: 12 }}>
            {view.notes.map((note, index) => (
              <li key={index} className="plain">{note.subject}: {note.message}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Items({ title, items }: { title: string; items: { name: string; description: string }[] }) {
  return (
    <div className="stack tight">
      <h3>{title}</h3>
      <ul className="stack tight">
        {items.map((item) => (
          <li key={item.name} className="plain">
            {spaced(item.name)} <span className="muted">{item.description}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Rule({ rule, lit, reference, children }: { rule: Requirement; lit: boolean; reference: (id: string) => ReactNode; children: ReactNode }) {
  return (
    <div id={rule.id} className={`panel-body item ${lit ? "lit" : ""}`}>
      <span className="mono">{rule.id}</span>
      <div className="stack tight">
        <strong className="plain">{rule.statement}</strong>
        <span className="small muted">Applies: <span className="plain">{rule.applicability}</span></span>
        {rule.sources.map((source, index) => (
          <blockquote key={index} className="quote">
            {source.kind === "owner_decision" ? <><Pill tone="design">Your decision</Pill> <span className="plain">{source.text}</span></> : (
              <>{reference(source.section_id)} <span className="plain">“{source.quote}”</span></>
            )}
          </blockquote>
        ))}
      </div>
      <div className="item-actions">{children}</div>
    </div>
  );
}
