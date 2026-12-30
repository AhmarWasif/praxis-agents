"use client";

import { useEffect, useRef, useState, type DragEvent } from "react";
import { Icon } from "@/components/icons";
import { useMode } from "@/components/shell";
import { Button, Dialog, Loading, Note, Problem } from "@/components/ui";
import { call, post, type Schemas } from "@/lib/api";
import { words } from "@/lib/errors";
import { size } from "@/lib/format";
import { highlight } from "@/lib/highlight";
import { useResource } from "@/lib/use-resource";

type Project = Schemas["ProjectView"];
type Added = Schemas["DocumentAdded"];

/** What cites a section: the ID of a requirement or need, and its quote. */
export type Citations = Map<string, { id: string; quote?: string }[]>;

const LIMITS = {
  local: "PDF, Word, Markdown or text, up to 5 MB each",
  owner: "Markdown or text, up to 4 MB each. PDF and Word are switched off here.",
  guest: "The demo works with its own document only: start it from the first page.",
};

/** The left half of Discovery: the documents, and the one that is read. */
export function Sources({ project, shown, section, cited, onShow, onChange, onCite }: {
  project: Project;
  shown: string | null;
  section: string | null;
  cited: Citations;
  onShow: (documentId: string) => void;
  onChange: () => Promise<void>;
  onCite: (id: string) => void;
}) {
  const mode = useMode();
  const picker = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState("");
  const [pasting, setPasting] = useState(false);
  const [over, setOver] = useState(false);
  const [found, setFound] = useState<Added["document"][]>([]);
  const base = `/projects/${project.id}`;
  const used = project.sources?.document_ids ?? [];
  const documents = [...project.documents].sort((a, b) => (a.position ?? 1_000) - (b.position ?? 1_000));

  async function during(name: string, work: () => Promise<void>) {
    setBusy(name);
    setError(null);
    try {
      await work();
    } catch (problem) {
      setError(problem);
    } finally {
      await onChange();
      setBusy("");
    }
  }

  const upload = (files: File[]) =>
    during("Reading…", async () => {
      setFound([]);
      // One at a time: the server reads one document at a time too.
      for (const file of files) {
        const added = await call<Added>("POST", `${base}/documents`, { file });
        setFound((old) => [...old, added.document]);
      }
    });

  const choose = (ids: string[]) =>
    during("Saving…", async () => {
      await call("PUT", `${base}/sources`, {
        json: { document_ids: ids, expected_revision: project.sources?.revision },
      });
    });

  const drop = {
    onDragOver: (event: DragEvent) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      setOver(true);
    },
    onDragLeave: () => setOver(false),
    onDrop: (event: DragEvent) => {
      event.preventDefault();
      setOver(false);
      const files = [...event.dataTransfer.files];
      if (files.length && !busy) void upload(files);
    },
  };
  const flagged = found.filter((document) => document.flags.length);
  const buttons = mode === "guest" ? null : (
    <div className="row tight">
      <Button small onClick={() => setPasting(true)} disabled={!!busy}>Paste text</Button>
      <Button small onClick={() => picker.current?.click()} disabled={!!busy}><Icon name="upload" size={15} />{busy || "Upload"}</Button>
    </div>
  );
  return (
    <section className={`panel source ${over ? "dropping" : ""}`} aria-label="Source documents" {...drop}>
      <header className="panel-head">
        <h2>Source documents</h2>
        {documents.length > 0 && buttons}
        <input
          ref={picker} type="file" multiple hidden accept={mode === "local" ? ".pdf,.docx,.md,.txt" : ".md,.txt"} aria-label="Upload documents"
          onChange={(event) => {
            const files = [...(event.target.files ?? [])];
            event.target.value = "";
            if (files.length) void upload(files);
          }}
        />
      </header>
      {(!!error || flagged.length > 0) && (
        <div className="panel-body stack">
          <Problem error={error} />
          {flagged.map((document) => (
            <Note key={document.id} tone="warn" title={`Not everything in ${document.name} was read`}>
              {document.flags.map((flag) => words(flag.code).toLowerCase()).join(", ")}. The text below is what Praxis uses.
            </Note>
          ))}
        </div>
      )}
      {documents.length === 0 ? (
        <div className="drop">
          <Icon name="document" size={30} />
          <p>Drop the documents that describe this process, or choose them.</p>
          {buttons}
          <span className="small">{LIMITS[mode]}</span>
        </div>
      ) : (
        <ol className="doc-list">
          {documents.map((document) => {
            const at = used.indexOf(document.id);
            const inUse = at >= 0;
            return (
              <li key={document.id} className={`${inUse ? "" : "unused"} ${shown === document.id ? "open" : ""}`}>
                <input
                  type="checkbox" checked={inUse} disabled={!!busy || (inUse && used.length === 1)}
                  aria-label={`Use ${document.name}`} title="Use as a source"
                  onChange={() => choose(inUse ? used.filter((id) => id !== document.id) : [...used, document.id])}
                />
                <button type="button" className="link wrap-any" aria-pressed={shown === document.id} onClick={() => onShow(document.id)}>
                  {document.name}
                </button>
                <span className="small muted num">{inUse ? `D${at + 1}` : "Not used"} · {size(document.size_bytes)}</span>
                {inUse && at > 0 && (
                  <Button
                    small kind="quiet" disabled={!!busy} aria-label={`Move ${document.name} up`}
                    onClick={() => {
                      const ids = [...used];
                      [ids[at - 1], ids[at]] = [ids[at]!, ids[at - 1]!];
                      void choose(ids);
                    }}
                  >
                    ↑
                  </Button>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {shown && <Reader key={shown} projectId={project.id} documentId={shown} revision={project.sources?.revision} section={section} cited={cited} onCite={onCite} />}
      {pasting && (
        <Paste
          onClose={() => setPasting(false)}
          onAdd={async (text) => {
            const added = await post<Added>(`${base}/documents/text`, { text });
            setFound([added.document]);
            setPasting(false);
            await onChange();
          }}
        />
      )}
    </section>
  );
}

/** The text Praxis works with, as it was read from the file, with every quote
 * that a requirement rests on marked in its place.
 */
function Reader({ projectId, documentId, revision, section, cited, onCite }: {
  projectId: string; documentId: string; revision?: number; section: string | null; cited: Citations; onCite: (id: string) => void;
}) {
  const { data, error, reload } = useResource<Schemas["DocumentView"]>(`/projects/${projectId}/documents/${documentId}`);
  const target = useRef<HTMLLIElement>(null);
  const first = useRef(true);
  useEffect(() => {
    if (first.current) first.current = false;
    else void reload(); // the numbers of its sections follow its place
  }, [revision, reload]);
  useEffect(() => {
    if (section) target.current?.scrollIntoView({ block: "center" });
  }, [data, section]);
  if (!data) return <Loading error={error} />;
  return (
    <div className="reader" tabIndex={0} role="region" aria-label={`Text of ${data.name}`}>
      <div className="reader-head"><span>Document text · untrusted content</span></div>
      {!!data.flags.length && (
        <p className="small muted" style={{ paddingTop: 10 }}>
          Skipped or changed while reading: {data.flags.map((flag) => `${words(flag.code)} (${flag.count})`).join(", ")}
        </p>
      )}
      <ol>
        {data.sections.map((item) => {
          const by = (item.id && cited.get(item.id)) || [];
          const lit = !!item.id && item.id === section;
          return (
            <li key={item.ordinal} ref={lit ? target : undefined} className={`passage ${lit ? "cited" : ""}`}>
              <div className="row between">
                <strong className="wrap-any">{item.heading_path.at(-1) ?? data.name}</strong>
                {item.id && <span className="mono muted">{item.id}</span>}
              </div>
              <pre>
                {highlight(withoutHeading(item), by.flatMap((c) => c.quote ?? [])).map((part, index) =>
                  part.quoted ? <mark key={index}>{part.text}</mark> : part.text,
                )}
              </pre>
              {by.length > 0 && (
                <div className="cites">
                  {[...new Set(by.map((c) => c.id))].map((id) => (
                    <button key={id} type="button" className="tag ref" title={`Show ${id}`} onClick={() => onCite(id)}>{id}</button>
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** A Markdown heading already stands above its text. */
const withoutHeading = ({ text, heading_path }: Schemas["DocumentView"]["sections"][number]) => {
  const [first, ...rest] = text.split("\n");
  return heading_path.length && first!.replace(/^#+\s*/, "").trim() === heading_path.at(-1) ? rest.join("\n").trim() : text;
};

function Paste({ onClose, onAdd }: { onClose: () => void; onAdd: (text: string) => Promise<void> }) {
  const [text, setText] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title="Paste text" onClose={onClose}>
      <label className="field">
        <span>Text of the process</span>
        <textarea className="input" rows={12} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
      </label>
      <Problem error={error} />
      <div className="row end">
        <Button kind="quiet" onClick={onClose}>Cancel</Button>
        <Button
          kind="primary" disabled={busy || !text.trim()}
          onClick={() => {
            setBusy(true);
            onAdd(text).catch((problem) => {
              setError(problem);
              setBusy(false);
            });
          }}
        >
          Add document
        </Button>
      </div>
    </Dialog>
  );
}
