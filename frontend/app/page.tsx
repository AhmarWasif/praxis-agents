"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { TryDemo } from "@/components/demo";
import { Icon } from "@/components/icons";
import { useDemo, useMode, useProjects } from "@/components/shell";
import { Button, Dialog, Loading, Note, Problem } from "@/components/ui";
import { post, type Schemas } from "@/lib/api";
import { ago } from "@/lib/format";
import { nextStep, progress } from "@/lib/progress";

const EMPTY = {
  local: "No projects yet. Try the demo, or create one for a process of your own.",
  guest: "No projects yet. Try the demo. Only you can see what you do in it, and it is cleared every day.",
  owner: "No projects yet. Create one for a process of your own.",
};

export default function ProjectsPage() {
  const { data, error } = useProjects();
  const mode = useMode();
  const [creating, setCreating] = useState(false);
  return (
    <>
      <section className="hero">
        <div className="hero-text">
          <h1>Turn process documents into governed agent workflows</h1>
          <p>Praxis extracts the rules, designs the agent team, and stops for your approval before anything is changed.</p>
          {mode !== "guest" && <Button onClick={() => setCreating(true)}><Icon name="plus" size={16} /> New project</Button>}
        </div>
        {mode !== "owner" && <TryDemo />}
      </section>
      <div className="stack">
        {data && <Problem error={error} />}
        {!data ? <Loading error={error} /> : (
          <>
            <h2>Projects</h2>
            {data.projects.length ? (
              <div className="cards">{data.projects.map((project) => <Card key={project.id} project={project} />)}</div>
            ) : (
              <p className="muted">{EMPTY[mode]}</p>
            )}
          </>
        )}
      </div>
      {creating && <NewProject onClose={() => setCreating(false)} />}
    </>
  );
}

function Card({ project }: { project: Schemas["ProjectListItem"] }) {
  const step = nextStep(project);
  return (
    <Link prefetch={false} className={`card project ${project.waiting_approvals ? "asks" : ""}`} href={`/projects/${project.id}/${step.page}`}>
      <div>
        <h3 className="wrap-any" style={{ fontSize: 18 }}>{project.name}</h3>
        <p className="objective wrap-any">{project.objective}</p>
      </div>
      <ol className="stages" aria-label="Progress">
        {progress(project).map(({ name, state, text }) => (
          <li key={name} className={state}>{name}<small>{text}</small></li>
        ))}
      </ol>
      <div className="card-foot">
        <strong>{step.text} <Icon name="arrow" size={16} /></strong>
        <span className="small muted" suppressHydrationWarning>{ago(project.last_activity)}</span>
      </div>
    </Link>
  );
}

function NewProject({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const demo = useDemo();
  const { reload } = useProjects();
  const [name, setName] = useState("");
  const [objective, setObjective] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const project = await post<Schemas["ProjectView"]>("/projects", { name, objective });
      void reload();
      router.push(`/projects/${project.id}/discovery`);
    } catch (problem) {
      setError(problem);
      setBusy(false);
    }
  }

  return (
    <Dialog title="New project" onClose={onClose}>
      <form className="stack" onSubmit={create}>
        {demo?.scripted && (
          <Note title="This is the scripted environment">
            Its replies are prepared for the demo documents only. Requirements cannot be extracted from your own here.
          </Note>
        )}
        <label className="field">
          <span>Name</span>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required autoFocus />
        </label>
        <label className="field">
          <span>Objective</span>
          <textarea className="input" rows={4} value={objective} onChange={(e) => setObjective(e.target.value)} maxLength={4000} required />
          <small>What the workflow should achieve, in your own words. It cannot be changed later.</small>
        </label>
        <Problem error={error} />
        <div className="row end">
          <Button kind="quiet" onClick={onClose}>Cancel</Button>
          <Button kind="primary" type="submit" disabled={busy || !name.trim() || !objective.trim()}>
            {busy ? "Creating…" : "Create project"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
