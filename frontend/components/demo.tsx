"use client";

import { useParams, useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Icon } from "@/components/icons";
import { useDemo, useProjects } from "@/components/shell";
import { Button, Dialog, Problem } from "@/components/ui";
import { call, get, post, type Schemas } from "@/lib/api";

export const STEPS: [string, string][] = [
  ["Discover", "Extract the rules of a triage procedure, each with its source"],
  ["Design", "See the agent team, its tools and its handoffs, and approve it"],
  ["Execute", "Follow a live run and decide on every write to the ticket"],
];

/** The prepared example. It makes a real project in the scripted environment;
 * nothing in it is confirmed or approved for the visitor.
 */
export function TryDemo() {
  const demo = useDemo();
  const router = useRouter();
  const { reload } = useProjects();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [asking, setAsking] = useState(false);

  async function start() {
    if (!demo?.scripted) return setAsking(true);
    setBusy(true);
    setError(null);
    try {
      const { name, text } = demo.document!;
      // A start that failed halfway left an empty project. A guest may have two.
      const { projects } = await get<Schemas["ProjectList"]>("/projects");
      const left = projects.find((p) => !p.documents && p.name === demo.project!.name);
      const project = left ?? (await post<Schemas["ProjectView"]>("/projects", demo.project));
      await call("POST", `/projects/${project.id}/documents`, { file: new File([text], name) });
      void reload();
      router.push(`/projects/${project.id}/discovery`);
    } catch (problem) {
      setError(problem);
      setBusy(false);
      void reload();
    }
  }

  return (
    <section className="demo" aria-label="Guided demo">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img className="demo-mark" src="/brand/mark.svg" alt="" />
      <div className="demo-body">
        <div>
          <span className="label">Guided demo</span>
          <h2>Engineering issue triage</h2>
        </div>
        <ol>
          {STEPS.map(([name, text]) => <li key={name}><span><strong>{name}.</strong> {text}</span></li>)}
        </ol>
        <Problem error={error} />
        <div className="row">
          <Button kind="primary" disabled={busy || !demo} onClick={start}>
            <Icon name="play" size={15} /> {busy ? "Preparing…" : "Try the demo"}
          </Button>
          <span className="small muted">
            {demo?.scripted ? "Free. Scripted replies, not live AI." : "Runs in its own scripted environment."}
          </span>
        </div>
      </div>
      {asking && (
        <Dialog title="Start the scripted environment" onClose={() => setAsking(false)}>
          <p>
            This app is connected to the real Praxis API, where agents call Claude and cost money. The demo has its own
            backend with prepared replies. Start it instead:
          </p>
          <pre className="input mono">{"# in backend/\npython -m tests.app_backend\n\n# in frontend/\nPRAXIS_API_URL=http://127.0.0.1:8123 npm run dev"}</pre>
          <div className="row end"><Button onClick={() => setAsking(false)}>Close</Button></div>
        </Dialog>
      )}
    </section>
  );
}

/** One line on what to do next. Only in the prepared example. */
export function Guide({ step, children }: { step: number; children: ReactNode }) {
  const demo = useDemo();
  const { projectId } = useParams<{ projectId?: string }>();
  const project = useProjects().data?.projects.find((p) => p.id === projectId);
  const [hidden, setHidden] = useState(false);
  if (hidden || !demo?.scripted || !project || project.name !== demo.project?.name) return null;
  return (
    <aside className="guide" aria-label="Demo guide">
      <span className="step">Step {step} of 6</span>
      <p>{children}</p>
      <Button small kind="quiet" onClick={() => setHidden(true)}>Hide</Button>
    </aside>
  );
}
