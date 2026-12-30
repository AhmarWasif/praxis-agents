"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useDemo, useServer } from "@/components/shell";
import { PaidNote } from "@/components/task";
import { Button, Problem } from "@/components/ui";
import { ApiError, post, type Schemas } from "@/lib/api";
import { spaced } from "@/lib/names";

type Version = Schemas["VersionView"];
type Field = Schemas["FieldSpec"];

/** The form follows the input fields of the approved workflow. ``first``: there
 * is no run yet, so this is the page, and a prepared ticket is already chosen.
 */
export function StartRun({ version, first, onChange }: { version: Version; first: boolean; onChange: () => Promise<void> }) {
  const router = useRouter();
  const server = useServer();
  // Kept until a start is known to have worked: sending the same one twice
  // never makes a second run.
  const [requestId] = useState(() => crypto.randomUUID());
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [choice, setChoice] = useState<number | "other" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const { input_fields: fields, limits } = version.workflow;
  // Prepared tickets, if they fit what this workflow asks for.
  const examples = (useDemo()?.examples ?? []).filter((e) => fields.length === 1 && fields.every((f) => f.name in e.input));
  const picked = !examples.length ? "other" : choice ?? (first ? 0 : null);
  const values = typeof picked === "number" ? examples[picked]!.input : typed;

  async function start(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const run = await post<Schemas["VersionRunStarted"]>(`/workflow-versions/${version.id}/runs`, {
        request_id: requestId,
        input: toInput(fields, values),
      });
      router.push(`/projects/${version.project_id}/runs/${run.run_id}`);
    } catch (problem) {
      setError(problem);
      setBusy(false);
      await onChange();
    }
  }

  const lost = error instanceof ApiError && error.code === "api_reply_lost";
  return (
    <section className={`panel ${first ? "first" : ""} ${examples.length ? "" : "plain-form"}`} aria-label="Start a run">
      <header className="panel-head"><h2>{first ? "Start the first run" : "Start a run"}</h2></header>
      <form className="panel-body stack" onSubmit={start}>
        <p className="muted">Runs version {version.number} of {version.workflow.name}, exactly as you approved it.</p>
        {examples.length > 0 && (
          <fieldset className="tickets">
            <legend>Choose a ticket</legend>
            {examples.map((example, index) => (
              <label key={example.title} className={`ticket ${picked === index ? "chosen" : ""}`}>
                <input type="radio" name="ticket" required checked={picked === index} onChange={() => setChoice(index)} />
                <small className="mono">#{Object.values(example.input).join(", ")}</small>
                <strong>{example.title}</strong>
                {first && <span className="says plain">{example.text}</span>}
                <small className="about">{example.about}</small>
              </label>
            ))}
            <label className={`ticket other ${picked === "other" ? "chosen" : ""}`}>
              <input type="radio" name="ticket" required checked={picked === "other"} onChange={() => setChoice("other")} />
              <span>Another ticket</span>
            </label>
          </fieldset>
        )}
        {picked === "other" && (
          <div className="stack narrow">
            {fields.map((field) => (
              <Input key={field.name} field={field} value={typed[field.name] ?? ""} onChange={(value) => { setChoice("other"); setTyped({ ...typed, [field.name]: value }); }} />
            ))}
          </div>
        )}
        <Problem error={error} />
        {lost && <p className="small">Starting it again here is safe: it cannot make a second run.</p>}
        <div className="stack go">
          <Button kind="primary" type="submit" disabled={busy || !server}>{busy ? "Starting…" : "Start run"}</Button>
          <PaidNote model={server?.run_model} limits={{ max_calls: limits.max_model_calls, max_total_tokens: limits.max_total_tokens }}>
            {server?.tool_mode === "live" ? `Reads real issues in ${server.resource}.` : "Works on made-up tickets."}
          </PaidNote>
        </div>
      </form>
    </section>
  );
}

function Input({ field, value, onChange }: { field: Field; value: string; onChange: (value: string) => void }) {
  const shared = {
    className: "input",
    value,
    required: field.required,
    onChange: (event: { target: { value: string } }) => onChange(event.target.value),
  };
  const choices = field.type === "boolean" ? ["true", "false"] : field.allowed_values;
  return (
    <label className="field">
      <span>{spaced(field.name)}{!field.required && " (optional)"}</span>
      {field.type === "enum" || field.type === "boolean" ? (
        <select {...shared}>
          <option value="">Choose…</option>
          {choices.map((choice) => (
            <option key={choice} value={choice}>{choice === "true" ? "yes" : choice === "false" ? "no" : choice}</option>
          ))}
        </select>
      ) : field.type === "integer" || field.type === "number" ? (
        <input {...shared} type="number" step={field.type === "integer" ? 1 : "any"} />
      ) : (
        <textarea {...shared} rows={field.type === "string_list" ? 4 : 2} />
      )}
      <small className="plain">{field.description}{field.type === "string_list" && " One per line."}</small>
    </label>
  );
}

export function toInput(fields: Field[], values: Record<string, string>): Record<string, unknown> {
  const input: Record<string, unknown> = {};
  for (const { name, type } of fields) {
    const value = values[name] ?? "";
    if (!value.trim()) continue; // left out: the server says so if it is needed
    if (type === "integer" || type === "number") input[name] = Number(value);
    else if (type === "boolean") input[name] = value === "true";
    else if (type === "string_list") input[name] = value.split("\n").map((v) => v.trim()).filter(Boolean);
    else input[name] = value;
  }
  return input;
}
