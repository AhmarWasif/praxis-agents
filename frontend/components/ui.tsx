"use client";

import { useEffect, useId, useRef, type ButtonHTMLAttributes, type KeyboardEvent, type ReactNode } from "react";
import { Icon, type IconName } from "@/components/icons";
import { describe } from "@/lib/errors";

export type Tone = "good" | "bad" | "design" | "act" | "agent" | "";

export function Pill({ tone = "", busy, children }: { tone?: Tone; busy?: boolean; children: ReactNode }) {
  return <span className={`pill ${tone} ${busy ? "busy" : ""}`}>{children}</span>;
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  kind?: "primary" | "design" | "act" | "quiet";
  small?: boolean;
};

export function Button({ kind, small, className = "", type = "button", ...rest }: ButtonProps) {
  return <button type={type} className={`btn ${kind ?? ""} ${small ? "small" : ""} ${className}`} {...rest} />;
}

export function Note({ tone = "", title, children }: { tone?: "bad" | "warn" | "design" | "good" | ""; title?: ReactNode; children?: ReactNode }) {
  return (
    <div className={`note ${tone}`} role={tone === "bad" ? "alert" : undefined}>
      {title && <strong>{title}</strong>}
      {children && <div>{children}</div>}
    </div>
  );
}

export function Problem({ error }: { error: unknown }) {
  return error ? <Note tone="bad">{describe(error)}</Note> : null;
}

export function Panel({ title, side, children, id }: { title?: ReactNode; side?: ReactNode; children: ReactNode; id?: string }) {
  return (
    <section className="panel" id={id}>
      {title && (
        <header className="panel-head">
          <h2>{title}</h2>
          {side}
        </header>
      )}
      {children}
    </section>
  );
}

/** Text written by a document, a ticket, a tool or a model. React shows it as
 * plain text; the frame says where it is from and that nobody vouches for it.
 */
export function Outside({ from, cut, children }: { from: string; cut?: boolean; children: ReactNode }) {
  return (
    <div className="outside">
      <div className="outside-head">
        <span>{from} · untrusted content</span>
        {cut && <span>Shortened</span>}
      </div>
      <div className="outside-body">{children}</div>
    </div>
  );
}

/** Any JSON as names and values. Nothing in it becomes a link or a page. */
export function Data({ value }: { value: unknown }): ReactNode {
  if (value === null || value === undefined) return <span className="muted">none</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <span className="muted">none</span>;
    return (
      <ul className="stack tight">
        {value.map((item, index) => (
          <li key={index}>
            <Data value={item} />
          </li>
        ))}
      </ul>
    );
  }
  if (typeof value === "object") {
    return (
      <dl className="facts">
        {Object.entries(value).map(([name, item]) => (
          <div key={name} style={{ display: "contents" }}>
            <dt>{name.replaceAll("_", " ")}</dt>
            <dd>
              <Data value={item} />
            </dd>
          </div>
        ))}
      </dl>
    );
  }
  if (typeof value === "boolean") return value ? "yes" : "no";
  return <span className="plain">{String(value)}</span>;
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog ref={ref} onCancel={(event) => { event.preventDefault(); onClose(); }} aria-label={title}>
      <div className="dialog">
        <h2>{title}</h2>
        {children}
      </div>
    </dialog>
  );
}

export function Loading({ error }: { error?: unknown }) {
  if (error) return <Problem error={error} />;
  return (
    <div className="panel skeleton" role="status">
      <span className="sr">Loading</span>
      <i /><i /><i />
    </div>
  );
}

export function Empty({ icon, title, children, action }: { icon: IconName; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="panel empty">
      <Icon name={icon} size={30} />
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

/** Tabs with the usual keys: arrows, Home and End. */
export function Tabs({ label, tabs, value, onChange, children }: {
  label: string; tabs: { id: string; name: string }[]; value: string; onChange: (id: string) => void; children: ReactNode;
}) {
  const base = useId();
  const list = useRef<HTMLDivElement>(null);
  function move(event: KeyboardEvent) {
    const at = tabs.findIndex((tab) => tab.id === value);
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const index = (to + tabs.length) % tabs.length;
    onChange(tabs[index]!.id);
    (list.current?.children[index] as HTMLElement | undefined)?.focus();
  }
  return (
    <>
      <div className="tabs" role="tablist" aria-label={label} ref={list} onKeyDown={move}>
        {tabs.map((tab) => (
          <button
            key={tab.id} type="button" role="tab" id={`${base}-${tab.id}`} aria-controls={`${base}-panel`}
            aria-selected={tab.id === value} tabIndex={tab.id === value ? 0 : -1} onClick={() => onChange(tab.id)}
          >
            {tab.name}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${base}-panel`} aria-labelledby={`${base}-${value}`} className="panel-body">{children}</div>
    </>
  );
}
