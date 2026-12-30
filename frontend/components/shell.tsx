"use client";

import Link from "next/link";
import { useParams, usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { Icon, type IconName } from "@/components/icons";
import { Logo } from "@/components/logo";
import type { Schemas } from "@/lib/api";
import { money } from "@/lib/format";
import type { Mode } from "@/lib/hosted";
import type { Demo } from "@/lib/demo";
import { progress, type StageInfo } from "@/lib/progress";
import { useResource, type Resource } from "@/lib/use-resource";

type Server = Schemas["ServerView"];
type Projects = Schemas["ProjectList"];

const ServerContext = createContext<Server | null>(null);
const ProjectsContext = createContext<Resource<Projects> | null>(null);
const DemoContext = createContext<Demo | null>(null);
const ModeContext = createContext<Mode>("local");

/** The server's own settings: its tools, limits and mode. Null until known. */
export const useServer = () => useContext(ServerContext);
export const useProjects = () => useContext(ProjectsContext)!;
/** Null until known. Whoever shows a price treats that as real money. */
export const useDemo = () => useContext(DemoContext);

/** Local app, guest of the public demo, or owner of the public site. */
export const useMode = () => useContext(ModeContext);

const ICON: Record<StageInfo["page"], IconName> = { discovery: "discovery", studio: "studio", runs: "runs" };
const FOLDED = "praxis.folded";

export function Shell({ mode, children }: { mode: Mode; children: ReactNode }) {
  // It stands alone: whoever sees it has no session to load anything with.
  if (usePathname() === "/welcome") return children;
  return <ModeContext value={mode}><Frame>{children}</Frame></ModeContext>;
}

function Frame({ children }: { children: ReactNode }) {
  const server = useResource<Server>("/server");
  const demo = useResource<Demo>("/demo");
  const projects = useResource<Projects>("/projects", () => 8_000);
  const path = usePathname();
  const router = useRouter();
  const { projectId } = useParams<{ projectId?: string }>();
  const [folded, setFolded] = useState(false);
  useEffect(() => setFolded(localStorage.getItem(FOLDED) === "1"), []);
  const list = projects.data?.projects ?? [];
  const project = list.find((p) => p.id === projectId);

  function fold() {
    localStorage.setItem(FOLDED, folded ? "" : "1");
    setFolded(!folded);
  }

  return (
    <ServerContext value={server.data}>
      <DemoContext value={demo.data}>
        <ProjectsContext value={projects}>
          <div className={`shell ${folded ? "folded" : ""}`}>
            <aside className="rail">
              <Link prefetch={false} href="/" className="brand" aria-label="Praxis, home">
                <Logo word={!folded} height={29} />
              </Link>
              <nav aria-label="Main">
                <Link prefetch={false} href="/" className="rail-link" title="Projects" aria-current={path === "/" ? "page" : undefined}>
                  <Icon name="projects" size={20} />
                  <span className={folded ? "sr" : ""}>Projects</span>
                </Link>
              </nav>
              {projectId && (
                <>
                  <div className="switch">
                    <select aria-label="Project" value={projectId} onChange={(e) => router.push(`/projects/${e.target.value}/discovery`)}>
                      {!project && <option value={projectId}>Project</option>}
                      {list.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                    <Icon name="chevron" size={16} />
                  </div>
                  <nav aria-label="Workflow" className="path">
                    <ol>
                      {(project ? progress(project) : []).map((stage) => (
                        <li key={stage.page} className={`${stage.state} ${stage.state === "done" ? "past" : ""}`}>
                          <Link
                            prefetch={false}
                            href={`/projects/${projectId}/${stage.page}`}
                            className="rail-link"
                            title={`${stage.name}: ${stage.text}`}
                            aria-current={path.startsWith(`/projects/${projectId}/${stage.page}`) ? "page" : undefined}
                          >
                            <span className="path-mark">
                              <Icon name={stage.state === "done" ? "check" : ICON[stage.page]} size={15} />
                            </span>
                            <span className={folded ? "sr" : "path-text"}>
                              {stage.name}
                              <small>{stage.text}</small>
                            </span>
                          </Link>
                        </li>
                      ))}
                    </ol>
                  </nav>
                </>
              )}
              <div className="rail-foot">
                <button type="button" className="fold" onClick={fold} aria-expanded={!folded}>
                  <Icon name="collapse" size={20} />
                  <span className={folded ? "sr" : ""}>{folded ? "Expand sidebar" : "Collapse"}</span>
                </button>
                <Environment server={server.data} demo={demo.data} folded={folded} />
                {!folded && demo.data?.scripted === false && <Spending />}
                {!folded && <Leave />}
              </div>
            </aside>
            <main className="main"><div className="page">{children}</div></main>
          </div>
        </ProjectsContext>
      </DemoContext>
    </ServerContext>
  );
}

/** What a click here can reach: nothing, Claude for money, or real issues. */
function Environment({ server, demo, folded }: { server: Server | null; demo: Demo | null; folded: boolean }) {
  if (!server || !demo) return <div className="env"><strong className={folded ? "sr" : ""}>Mode unknown</strong></div>;
  const live = server.tool_mode === "live";
  const [title, text] = demo.scripted
    ? ["Scripted demo", "Prepared replies, made-up tickets, simulated costs."]
    : live
      ? ["Live, read only", `Real Claude calls. Reads issues in ${server.resource}.`]
      : ["Sandbox", "Real Claude calls on made-up tickets."];
  return (
    <div className={`env ${live ? "live" : ""}`} title={`${title}: ${text}`}>
      <strong><span className={folded ? "sr" : ""}>{title}</span></strong>
      <span className={folded ? "sr" : ""}>{text}</span>
    </div>
  );
}

/** What Claude has cost, against the limits that the worker enforces. */
function Spending() {
  const { data, error } = useResource<Schemas["SpendingView"]>("/spending", () => 60_000);
  if (!data) return error ? <p className="spending">Claude spending is unknown.</p> : null;
  return (
    <div className="spending" aria-label="Claude spending">
      {data.paused && <strong>Claude calls are paused.</strong>}
      <span>Today <b className="num">{money(data.today_usd)}</b> of {money(data.daily_limit_usd)}</span>
      <span>Month <b className="num">{money(data.month_usd)}</b> of {money(data.monthly_limit_usd)}</span>
    </div>
  );
}

function Leave() {
  const mode = useMode();
  const [busy, setBusy] = useState(false);
  if (mode === "local") return null;
  async function leave() {
    setBusy(true);
    await fetch("/auth/leave", { method: "POST" }).catch(() => null);
    location.assign("/welcome");
  }
  return <button type="button" className="fold" disabled={busy} onClick={leave}>{mode === "guest" ? "Leave demo" : "Sign out"}</button>;
}

export function PageHead({ title, children, side }: { title: ReactNode; children?: ReactNode; side?: ReactNode }) {
  const { projectId } = useParams<{ projectId?: string }>();
  const project = useProjects().data?.projects.find((p) => p.id === projectId);
  return (
    <>
      <nav aria-label="Breadcrumb" className="crumbs">
        <Link prefetch={false} href="/">All projects</Link>
        <Icon name="chevron" size={13} />
        <span aria-current="true" className="wrap-any">{project?.name ?? "Project"}</span>
      </nav>
      <div className="page-head">
        <div>
          <h1>{title}</h1>
          {children}
        </div>
        {side}
      </div>
    </>
  );
}
