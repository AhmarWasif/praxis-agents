"use client";

import { useState } from "react";
import { STEPS } from "@/components/demo";
import { Icon } from "@/components/icons";
import { Button, Problem } from "@/components/ui";
import { ApiError } from "@/lib/api";

/** Asks for a demo session of one's own. The demo may have to wake up first. */
export function EnterDemo() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function enter() {
    setBusy(true);
    setError(null);
    const reply = await fetch("/auth/demo", { method: "POST" }).catch(() => null);
    if (reply?.ok) return location.assign("/");
    const { error: code = "demo_unavailable" } = await (reply?.json().catch(() => ({})) ?? {});
    setError(new ApiError(reply?.status ?? 0, code));
    setBusy(false);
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
          <Button kind="primary" disabled={busy} onClick={enter}>
            <Icon name="play" size={15} /> {busy ? "Waking the demo…" : "Open the demo"}
          </Button>
          <span className="small muted">{busy ? "This can take half a minute." : "Free, no account. Scripted replies, not live AI."}</span>
        </div>
      </div>
    </section>
  );
}
