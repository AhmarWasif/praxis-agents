"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback } from "react";
import { isMoving, RunStatus } from "@/components/run-status";
import { StartRun } from "@/components/start-run";
import { Guide } from "@/components/demo";
import { PageHead, useDemo, useProjects } from "@/components/shell";
import { Empty, Loading, Note, Problem } from "@/components/ui";
import { ApiError, type Schemas } from "@/lib/api";
import { describe } from "@/lib/errors";
import { ago, count, money } from "@/lib/format";
import { useResource } from "@/lib/use-resource";

type Runs = Schemas["RunList"];

export default function RunsPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const runs = useResource<Runs>(`/projects/${projectId}/runs`, (list) =>
    list.runs.some((run) => isMoving(run.status)) ? 2_000 : 8_000,
  );
  const versions = useResource<Schemas["VersionList"]>(`/projects/${projectId}/workflow-versions`);
  // The newest approved one counts until a newer one is approved.
  const active = versions.data?.versions.findLast((v) => v.approved_at);
  const version = useResource<Schemas["VersionView"]>(active ? `/workflow-versions/${active.id}` : null);
  const { reload: reloadList } = useProjects();
  const { reload: reloadRuns } = runs;
  const { reload: reloadVersion } = version;
  const refresh = useCallback(async () => {
    await Promise.all([reloadList(), reloadRuns(), reloadVersion()]);
  }, [reloadList, reloadRuns, reloadVersion]);

  const scripted = useDemo()?.scripted;

  if (!runs.data || !versions.data) return <><PageHead title="Execution" /><Loading error={runs.error ?? versions.error} /></>;
  const list = runs.data.runs;
  const refused = version.data?.runs_refused;
  return (
    <>
      <PageHead title="Execution"><p>Run the approved workflow and decide on every write before it happens.</p></PageHead>
      {version.data && !refused && <Guide step={5}>{list.length ? "Try another ticket. The one that claims to be approved already is worth a look." : "Choose one of the prepared tickets and start the run."}</Guide>}
      <Problem error={runs.error ?? version.error} />
      {!active ? (
        <Empty icon="runs" title="Approve a design first" action={<Link prefetch={false} className="btn design" href={`/projects/${projectId}/studio`}>Go to Agent Studio</Link>}>
          Only a design you approved can run.
        </Empty>
      ) : (
        <div className={list.length ? "split" : ""}>
          {list.length > 0 && (
            <div className="panel table-wrap">
              <table className="table runs-table">
                <thead>
                  <tr><th>Run</th><th>Status</th><th>Version</th><th className="end">Model calls</th><th className="end">Tool calls</th><th className="end">{scripted ? "Simulated cost" : "Cost"}</th></tr>
                </thead>
                <tbody>
                  {list.map((run) => (
                    <tr key={run.run_id}>
                      <td>
                        <Link prefetch={false} href={`/projects/${projectId}/runs/${run.run_id}`} className="row-link">
                          <span suppressHydrationWarning>{ago(run.created_at)}</span><span className="mono muted">{run.run_id.slice(0, 8)}</span>
                        </Link>
                      </td>
                      <td><RunStatus status={run.status} /></td>
                      <td>{run.version_number}{run.tool_mode === "live" ? ", live" : ""}</td>
                      <td className="end num">{count(run.model_calls)}</td>
                      <td className="end num">{count(run.tool_calls)}</td>
                      <td className="end num">{money(run.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="sticky">
            {version.data && (refused ? (
              <Note tone="bad" title="New runs cannot start">{describe(new ApiError(409, refused))}</Note>
            ) : (
              <StartRun key={version.data.id} version={version.data} first={!list.length} onChange={refresh} />
            ))}
          </div>
        </div>
      )}
    </>
  );
}
