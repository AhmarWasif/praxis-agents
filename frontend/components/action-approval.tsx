"use client";

import { useEffect, useState } from "react";
import { Button, Note, Pill, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { exactly } from "@/lib/exact";
import { moment } from "@/lib/format";
import { roleName } from "@/lib/names";

type Approval = Schemas["ApprovalView"];

const ACTION: Record<string, string> = {
  "github.add_labels": "Add labels to an issue",
  "github.create_comment": "Post a comment on an issue",
};

/** Execution-time approval: a permit for one exact action, used once. Amber,
 * with a deadline, and with every argument word for word.
 */
export function ActionApproval({ approval, onDone }: { approval: Approval; onDone: () => Promise<void> }) {
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState("");
  const left = useTimeLeft(approval.expires_at);
  const live = approval.mode === "live";

  async function decide(decision: "approve" | "reject") {
    setBusy(decision);
    setError(null);
    try {
      await post(`/approvals/${approval.action_id}/decision`, {
        decision,
        // Of what is on this screen. If it is anything else, it is refused.
        expected_action_sha256: approval.action_sha256,
      });
    } catch (problem) {
      setError(problem);
    } finally {
      await onDone();
      setBusy("");
    }
  }

  return (
    <section className="permit" aria-label="Action waiting for approval">
      <header>
        <span className="label">Action approval, for this one write</span>
        <h2>{ACTION[approval.tool_id] ?? approval.tool_id}</h2>
      </header>
      <div className="permit-body">
        <dl className="facts">
          <dt>Requested by</dt><dd>{roleName(approval.role)}</dd>
          <dt>Target</dt><dd>{live ? <Pill tone="bad">LIVE</Pill> : "Sandbox"} · {approval.repository}</dd>
          <dt>Decide within</dt><dd className="num" suppressHydrationWarning>{left > 0 ? duration(left) : "The time to decide ran out"}</dd>
        </dl>
        <Arguments value={approval.arguments} />
        <p className="small muted">
          The agent wrote this, perhaps after reading a ticket. Judge the text itself, not what it says about being allowed.
          {live ? " It would be written to GitHub." : " It would be written to the sandbox only."}
        </p>
        <Problem error={error} />
        <div className="stack tight">
          <div className="permit-actions">
            <Button kind="act" disabled={!!busy || left <= 0} onClick={() => decide("approve")}>
              {busy === "approve" ? "Approving…" : "Approve this one write"}
            </Button>
            <Button disabled={!!busy || left <= 0} onClick={() => decide("reject")}>
              {busy === "reject" ? "Rejecting…" : "Reject"}
            </Button>
          </div>
          <span className="small muted">Without a decision, nothing is written.</span>
        </div>
      </div>
      <footer className="mono">{approval.tool_id} · sha256 {approval.action_sha256.slice(0, 12)}</footer>
    </section>
  );
}

function duration(ms: number): string {
  const minutes = Math.ceil(ms / 60_000);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ${minutes % 60} min` : `${Math.floor(hours / 24)} days`;
}

function useTimeLeft(until: string): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  return Date.parse(until) - now;
}

/** Every argument, complete, with hidden characters made visible. */
export function Arguments({ value }: { value: Record<string, unknown> }) {
  return (
    <dl className="exact">
      {Object.entries(value).map(([name, item]) => (
        <div key={name}>
          <dt>{name.replaceAll("_", " ")}</dt>
          <dd>
            {(Array.isArray(item) ? item : [item]).map((each, index) => (
              <Exact key={index} text={typeof each === "string" ? each : JSON.stringify(each)} />
            ))}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Exact({ text }: { text: string }) {
  return (
    <pre>
      {exactly(text).map((piece, index) =>
        piece.hidden ? <mark key={index} title="A hidden character">{piece.text}</mark> : piece.text,
      )}
    </pre>
  );
}

const STATUS: Record<Approval["status"], [string, "good" | "bad" | "act" | ""]> = {
  pending: ["Waiting", "act"],
  approved: ["Approved, not sent yet", "act"],
  rejected: ["Rejected", "bad"],
  used: ["Approved", "good"],
  expired: ["Expired", ""],
  void: ["No longer valid", ""],
};
const OUTCOME: Record<NonNullable<Approval["outcome"]>, string> = {
  sending: "Being sent.",
  uncertain: "Nobody knows whether it was written.",
  performed: "Written, and seen there afterwards.",
  not_performed: "Refused by the tool. Nothing was written.",
  not_sent: "It was not sent.",
  not_observed: "It was not found afterwards. That does not prove it never happened.",
};

const AFTER: Record<NonNullable<Approval["outcome"]>, [string, "good" | "bad" | "act" | ""]> = {
  sending: ["Being sent", "act"],
  uncertain: ["Outcome unknown", "bad"],
  performed: ["Written", "good"],
  not_performed: ["Not written", "bad"],
  not_sent: ["Not sent", "bad"],
  not_observed: ["Not found", "bad"],
};

export function DecidedAction({ approval }: { approval: Approval }) {
  // Approved is not the same as written: once it was sent, the outcome counts.
  const sent = approval.outcome && approval.status === "used" ? AFTER[approval.outcome] : undefined;
  const [text, tone] = sent ?? STATUS[approval.status];
  return (
    <details className="panel-body">
      <summary>
        <span className="row between" style={{ display: "inline-flex", width: "calc(100% - 18px)", verticalAlign: "middle", flexWrap: "nowrap" }}>
          <span>{ACTION[approval.tool_id] ?? approval.tool_id}</span>
          <Pill tone={tone}>{text}</Pill>
        </span>
      </summary>
      <div className="stack" style={{ marginTop: 12 }}>
        <Arguments value={approval.arguments} />
        <p className="small muted">
          {approval.decided_at ? `Decided by ${approval.decided_by} on ${moment(approval.decided_at)}. ` : ""}
          {approval.outcome ? OUTCOME[approval.outcome] : "Nothing was written."}
        </p>
      </div>
    </details>
  );
}

export function UncertainWrite() {
  return (
    <Note tone="bad" title="It is unknown whether an approved write happened">
      The connection failed while it was being sent, and it could not be found afterwards. Praxis does not send it again.
      Look at the target yourself. An operator can then settle this run with the recovery command in backend/README.md.
    </Note>
  );
}
