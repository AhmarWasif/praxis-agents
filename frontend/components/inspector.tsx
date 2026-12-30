"use client";

import Link from "next/link";
import { useState } from "react";
import { Icon } from "@/components/icons";
import { useServer } from "@/components/shell";
import { Pill, Tabs } from "@/components/ui";
import type { Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { INPUT, OUTPUT } from "@/lib/graph";
import { initials, roleName, spaced } from "@/lib/names";

type Workflow = Schemas["WorkflowConfig"];
type Role = Schemas["RoleDefinition"];
type Field = Schemas["FieldSpec"];

const TABS = [
  { id: "overview", name: "Overview" },
  { id: "instructions", name: "Instructions" },
  { id: "tools", name: "Tools" },
  { id: "policies", name: "Policies" },
  { id: "handoff", name: "Handoff" },
];

/** A tool that writes always looks different: it stops and asks the owner. */
export function Tool({ id }: { id: string }) {
  const tool = useServer()?.tools.find((t) => t.id === id);
  if (tool?.effect === "write") return <span className="tag write" title="Every use waits for your approval">{id}</span>;
  return <span className="tag" title={tool?.description}>{id}</span>;
}

/** Everything the configuration says about what is selected on the canvas. */
export function Inspector({ workflow, selected, projectId }: { workflow: Workflow; selected: string; projectId: string }) {
  const [tab, setTab] = useState("overview"); // stays when another agent is chosen
  const role = workflow.roles.find((r) => r.id === selected);
  if (!role) {
    const input = selected === INPUT;
    return (
      <section className="panel" aria-label="Inspector">
        <div className="inspector-head" style={{ paddingBottom: 16 }}>
          <span className="avatar big system"><Icon name={input ? "input" : "output"} size={22} /></span>
          <div><h2>{input ? "Workflow input" : "Workflow output"}</h2><p>{input ? "Given once, when a run starts." : "Checked against these fields before a run may finish."}</p></div>
        </div>
        <div className="panel-body" style={{ paddingTop: 0 }}><Fields fields={selected === OUTPUT ? workflow.output_fields : workflow.input_fields} /></div>
      </section>
    );
  }
  return (
    <section className="panel" aria-label="Inspector">
      <div className="inspector-head">
        <span className="avatar big" aria-hidden>{initials(role.id)}</span>
        <div><h2>{roleName(role.id)}</h2><p className="plain">{role.goal}</p></div>
      </div>
      <Tabs label={`About ${roleName(role.id)}`} tabs={TABS} value={tab} onChange={setTab}>
        {tab === "overview" && <Overview role={role} />}
        {tab === "instructions" && <p className="plain prose">{role.instructions}</p>}
        {tab === "tools" && <Tools role={role} />}
        {tab === "policies" && <Policies role={role} workflow={workflow} projectId={projectId} />}
        {tab === "handoff" && (role.handoff_fields.length
          ? <Fields fields={role.handoff_fields} />
          : <p className="muted">This agent hands nothing to another agent. It delivers the workflow output.</p>)}
      </Tabs>
    </section>
  );
}

function Overview({ role }: { role: Role }) {
  return (
    <div className="stack">
      <h3>Responsibilities</h3>
      <ul className="bullets">{role.responsibilities.map((text) => <li key={text} className="plain">{text}</li>)}</ul>
    </div>
  );
}

function Tools({ role }: { role: Role }) {
  const tools = useServer()?.tools ?? [];
  if (!role.tools.length) return <p className="muted">No tools. It works only with what other agents hand to it.</p>;
  return (
    <ul className="stack">
      {role.tools.map((id) => {
        const tool = tools.find((t) => t.id === id);
        return (
          <li key={id} className="stack tight">
            <span className="row"><Tool id={id} />{tool && (tool.effect === "write" ? <Pill tone="act">Approval for every use</Pill> : <Pill>Read only</Pill>)}</span>
            {tool && <span className="muted plain">{tool.description}</span>}
          </li>
        );
      })}
    </ul>
  );
}

function Policies({ role, workflow, projectId }: { role: Role; workflow: Workflow; projectId: string }) {
  const rules = workflow.requirements.filter((rule) => role.requirement_ids.includes(rule.id));
  if (!rules.length) return <p className="muted">No policy is assigned to this agent.</p>;
  return (
    <ul className="stack">
      {rules.map((rule) => (
        <li key={rule.id} className="item" style={{ gridTemplateColumns: "40px minmax(0, 1fr)" }}>
          <span className="mono">{rule.id}</span>
          <div className="stack tight">
            <strong className="plain">{rule.statement}</strong>
            <span className="muted small plain">Applies: {rule.applicability}</span>
            {rule.sources.map((source, index) => (
              <span key={index} className="quote">
                {source.kind === "owner_decision" ? <Pill tone="design">Your decision</Pill> : (
                  <Link prefetch={false} className="tag ref" href={`/projects/${projectId}/discovery#${source.section_id}`} title="Open the source">{source.section_id}</Link>
                )}
              </span>
            ))}
          </div>
        </li>
      ))}
    </ul>
  );
}

function Fields({ fields }: { fields: Field[] }) {
  return (
    <div className="table-wrap" style={{ margin: "0 -18px -16px" }}>
      <table className="table">
        <thead><tr><th>Field</th><th>Type</th><th>Description</th></tr></thead>
        <tbody>
          {fields.map((field) => (
            <tr key={field.name}>
              <td><strong>{spaced(field.name)}</strong>{!field.required && <div className="small muted">Optional</div>}</td>
              <td className="muted">{field.allowed_values.length ? "One of" : words(field.type)}</td>
              <td className="plain">
                {field.description}
                {field.allowed_values.length > 0 && <div className="row tight" style={{ marginTop: 6 }}>{field.allowed_values.map((v) => <span key={v} className="tag">{v}</span>)}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
