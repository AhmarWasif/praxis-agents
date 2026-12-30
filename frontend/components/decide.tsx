"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import { Button, Dialog, Problem } from "@/components/ui";
import { useDemo } from "@/components/shell";
import { post, type Schemas } from "@/lib/api";

type Brief = Schemas["BriefView"];
type Decision = Schemas["OwnerDecision-Input"];
type Question = Schemas["Question"];

export type Asking =
  | { kind: "answer"; question: Question }
  | { kind: "withdraw" | "restore"; id: string; text: string }
  | { kind: "narrow"; id: string; text: string; applicability: string }
  | { kind: "rule" | "need" | "summary" };

const TITLE = {
  answer: "Answer this question",
  withdraw: "Withdraw this",
  restore: "Restore this",
  narrow: "Edit when this applies",
  rule: "Add a requirement",
  need: "Add an external need",
  summary: "Correct the summary",
};

/** One decision of the owner. The server makes a new revision of the brief from
 * it, or refuses it; nothing is decided here.
 */
export function Decide({ view, asking, open, onClose, onDone }: {
  view: Brief;
  asking: Asking;
  open: Question[];
  onClose: () => void;
  onDone: () => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [detail, setDetail] = useState(
    asking.kind === "narrow" ? asking.applicability : asking.kind === "summary" ? view.brief.summary : "",
  );
  const [effect, setEffect] = useState<"read" | "write">("read");
  const [also, setAlso] = useState<string[]>([]);
  const [rules, setRules] = useState<Record<string, { keep: string; when: string }>>({});
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const question = asking.kind === "answer" ? asking.question : null;
  const example = useDemo()?.answers?.find((a) => a.question === question?.question)?.answer;
  const contradiction = question?.kind === "contradiction";
  const involved = contradiction
    ? view.brief.requirements.filter((r) => question!.requirement_ids.includes(r.id))
    : [];

  function decision(): Decision {
    const base: Decision = {
      text, withdraws: [], applies_when: [], adds: [], adds_needs: [], restores: [], also_answers: [],
    };
    switch (asking.kind) {
      case "answer":
        return {
          ...base,
          question_id: asking.question.id,
          also_answers: also,
          withdraws: involved.filter((r) => rules[r.id]?.keep === "no").map((r) => r.id),
          applies_when: involved
            .filter((r) => rules[r.id]?.keep === "when")
            .map((r) => ({ requirement_id: r.id, applicability: rules[r.id]!.when })),
        };
      case "withdraw":
        return { ...base, withdraws: [asking.id] };
      case "restore":
        return { ...base, restores: [asking.id] };
      case "narrow":
        return { ...base, applies_when: [{ requirement_id: asking.id, applicability: detail }] };
      case "rule":
        return { ...base, adds: [{ statement: text, applicability: detail }] };
      case "need":
        return { ...base, adds_needs: [{ description: detail, effect, section_ids: [] }] };
      case "summary":
        return { ...base, corrects: { summary: detail } };
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post(`/briefs/${view.id}/decisions`, { expected_sha256: view.sha256, decisions: [decision()] });
      await onDone();
      onClose();
    } catch (problem) {
      setError(problem);
      setBusy(false);
    }
  }

  const others = open.filter((q) => q.id !== question?.id && q.kind === "missing");
  return (
    <Dialog title={TITLE[asking.kind]} onClose={onClose}>
      <form className="stack" onSubmit={save}>
        {question && (
          <div className="note design">
            <strong className="plain">{question.question}</strong>
            <span className="plain">{question.why}</span>
          </div>
        )}
        {"text" in asking && (
          <p className="plain muted">
            {asking.id}: {asking.text}
          </p>
        )}
        {involved.map((rule) => {
          const now = rules[rule.id] ?? { keep: "yes", when: rule.applicability };
          const set = (change: Partial<typeof now>) => setRules({ ...rules, [rule.id]: { ...now, ...change } });
          return (
            <fieldset key={rule.id} className="choice">
              <legend className="plain">{rule.id}: {rule.statement}</legend>
              {([["yes", "Applies as it is"], ["when", "Applies only when…"], ["no", "Does not apply"]] as const).map(
                ([value, label]) => (
                  <label key={value} className="check">
                    <input type="radio" name={rule.id} checked={now.keep === value} onChange={() => set({ keep: value })} />
                    {label}
                  </label>
                ),
              )}
              {now.keep === "when" && (
                <input className="input" aria-label={`When ${rule.id} applies`} value={now.when} onChange={(e) => set({ when: e.target.value })} required />
              )}
            </fieldset>
          );
        })}
        {asking.kind === "narrow" && (
          <Text label="Applies when" value={detail} onChange={setDetail} />
        )}
        {asking.kind === "summary" && <Text label="Summary" rows={5} value={detail} onChange={setDetail} />}
        {asking.kind === "need" && (
          <>
            <Text label="What it must be able to see or do" value={detail} onChange={setDetail} />
            <label className="field">
              <span>Effect</span>
              <select className="input" value={effect} onChange={(e) => setEffect(e.target.value as "read" | "write")}>
                <option value="read">Reads something</option>
                <option value="write">Changes something outside</option>
              </select>
            </label>
          </>
        )}
        <Text
          label={asking.kind === "rule" ? "Requirement" : asking.kind === "answer" ? "Your answer" : "Your reason"}
          value={text}
          onChange={setText}
          focus
          hint={
            question && !contradiction
              ? "It becomes a requirement in exactly your words."
              : "Kept word for word with this change."
          }
        />
        {example && text !== example && (
          <Button small style={{ justifySelf: "start" }} onClick={() => setText(example)}>Use the example answer</Button>
        )}
        {asking.kind === "rule" && <Text label="Applies when" value={detail} onChange={setDetail} />}
        {question && others.length > 0 && (
          <fieldset className="choice">
            <legend>This also answers</legend>
            {others.map((other) => (
              <label key={other.id} className="check">
                <input
                  type="checkbox"
                  checked={also.includes(other.id)}
                  onChange={(e) => setAlso(e.target.checked ? [...also, other.id] : also.filter((id) => id !== other.id))}
                />
                <span className="plain">{other.question}</span>
              </label>
            ))}
          </fieldset>
        )}
        <Problem error={error} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <Button kind="quiet" onClick={onClose}>Cancel</Button>
          <Button kind="design" type="submit" disabled={busy || !text.trim()}>
            {busy ? "Saving…" : "Save decision"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function Text({ label, value, onChange, hint, rows = 2, focus }: {
  label: string; value: string; onChange: (value: string) => void; hint?: ReactNode; rows?: number; focus?: boolean;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <textarea className="input" rows={rows} value={value} onChange={(e) => onChange(e.target.value)} required autoFocus={focus} />
      {hint && <small>{hint}</small>}
    </label>
  );
}
