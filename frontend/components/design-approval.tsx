"use client";

import Link from "next/link";
import { useState } from "react";
import { Icon } from "@/components/icons";
import { Tool } from "@/components/inspector";
import { Button, Note, Pill, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { describe } from "@/lib/errors";
import { ApiError } from "@/lib/api";
import { moment } from "@/lib/format";
import { roleName } from "@/lib/names";

type Version = Schemas["VersionView"];

/** Design-time approval: signing a plan. Teal, once per version, and it names
 * everything the plan may ask for later. It lets nothing happen by itself.
 */
export function DesignApproval({ version, latest, onDone }: {
  version: Version; latest: boolean; onDone: () => Promise<void>;
}) {
  const [accepted, setAccepted] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const needed = [...version.write_requests, ...version.needs_acceptance].map((n) => n.need_id);
  const missing = needed.filter((id) => !accepted.includes(id));
  const approved = !!version.approved_at;
  const refusal = version.approval_refused;

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      await post(`/workflow-versions/${version.id}/approve`, {
        expected_draft_sha256: version.draft_sha256,
        accepted_need_ids: accepted,
      });
    } catch (problem) {
      setError(problem);
    } finally {
      await onDone();
      setBusy(false);
    }
  }

  const box = (id: string) => ({
    type: "checkbox",
    checked: approved ? !!version.accepted_need_ids?.includes(id) : accepted.includes(id),
    disabled: approved || !!refusal || busy,
    onChange: (event: React.ChangeEvent<HTMLInputElement>) =>
      setAccepted(event.target.checked ? [...accepted, id] : accepted.filter((x) => x !== id)),
  });

  return (
    <section className="signoff" aria-label="Design approval">
      <header>
        <span className="label">Before any run</span>
        <div className="row between">
          <h2>Design approval</h2>
          {approved ? <Pill tone="good">Approved</Pill> : <Pill>Version {version.number}</Pill>}
        </div>
      </header>
      <div className="signoff-body">
      {version.write_requests.length > 0 && (
        <div className="stack" style={{ "--gap": "11px" } as React.CSSProperties}>
          <h3>{approved ? "Allowed to request" : "Allow this workflow to request"}</h3>
          {version.write_requests.map((item) => (
            <label key={item.need_id} className="check">
              <input {...box(item.need_id)} />
              <span className="stack" style={{ "--gap": "3px" } as React.CSSProperties}>
                <span className="plain">{item.description}</span>
                <span className="row small muted" style={{ "--gap": "5px" } as React.CSSProperties}>
                  {item.need_id} · {item.role_ids.map(roleName).join(", ")}
                  {item.tools.map((id) => <Tool key={id} id={id} />)}
                </span>
              </span>
            </label>
          ))}
        </div>
      )}
      {version.needs_acceptance.length > 0 && (
        <div className="stack" style={{ "--gap": "11px" } as React.CSSProperties}>
          <h3>Left to a person</h3>
          {version.needs_acceptance.map((gap) => (
            <label key={gap.need_id} className="check">
              <input {...box(gap.need_id)} />
              <span>
                <span className="plain">{gap.description}</span>
                <span className="plain small muted" style={{ display: "block" }}>{gap.need_id} · {gap.reason}</span>
              </span>
            </label>
          ))}
        </div>
      )}
      {approved ? (
        <>
          <p className="small muted">Approved on {moment(version.approved_at!)}, for this exact version. During a run, every write still needs its own approval.</p>
          {version.runs_refused ? (
            <Note tone="warn">{describe(new ApiError(409, version.runs_refused))}</Note>
          ) : (
            <Link prefetch={false} className="btn primary" href={`/projects/${version.project_id}/runs`}>Go to Execution <Icon name="arrow" size={16} /></Link>
          )}
        </>
      ) : refusal ? (
        <Note tone="warn">{describe(new ApiError(409, refusal))}</Note>
      ) : (
        <>
          <p className="small muted">
            This allows runs of this exact version. It approves no action: each write stops the run and needs its own approval.
          </p>
          <Button kind="design" disabled={busy || missing.length > 0 || !latest} onClick={approve}>
            {busy ? "Approving…" : "Approve design"}
          </Button>
          {missing.length > 0 && <p className="small muted">Select {missing.join(", ")} to approve, or edit the design.</p>}
        </>
      )}
      <Problem error={error} />
      <span className="mono muted" title="The exact design you are approving">sha256 {version.draft_sha256.slice(0, 12)}</span>
      </div>
    </section>
  );
}
