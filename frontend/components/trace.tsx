"use client";

import { useDemo } from "@/components/shell";
import { Icon, type IconName } from "@/components/icons";
import { Tool } from "@/components/inspector";
import { Data, Outside, Pill } from "@/components/ui";
import { clock, count, money, seconds } from "@/lib/format";
import { initials, roleName } from "@/lib/names";
import type { Item, Stage } from "@/lib/timeline";

const ICON: Record<Item["kind"], IconName> = { model: "model", tool: "tool", handoff: "handoff", note: "note" };

/** Everything a run did, by agent and in order. */
export function Trace({ stages }: { stages: Stage[] }) {
  const scripted = useDemo()?.scripted;
  return (
    <>
      <div className="trace-grid trace-top" aria-hidden>
        <span>Event</span><span>Latency</span><span>Tokens</span><span>{scripted ? "Sim. cost" : "Cost"}</span>
      </div>
      <ol className="trace">
        {stages.map((stage) => (
          <li key={stage.key} className={stage.role ? "agent" : ""}>
            <header>
              {stage.role ? <span className="avatar tiny" aria-hidden>{initials(stage.role)}</span> : <span className="avatar tiny system"><Icon name="projects" size={14} /></span>}
              <h3>{stage.role ? roleName(stage.role) : "Praxis runtime"}</h3>
              <time className="small muted num" dateTime={stage.at} suppressHydrationWarning>{clock(stage.at)}</time>
            </header>
            <ul>{stage.items.map((item) => <Entry key={item.key} item={item} />)}</ul>
          </li>
        ))}
      </ol>
    </>
  );
}

function Entry({ item }: { item: Item }) {
  const { call, handoff } = item;
  const more = !!(call || handoff);
  const head = (
    <span className="trace-grid">
      <span className="entry-main">
        <Icon name={ICON[item.kind]} size={16} />
        {item.kind === "tool" ? <Tool id={item.title} /> : <span className="plain">{item.title}</span>}
        {item.decision && <Pill tone={item.decision.startsWith("Approved") ? "act" : "bad"}>{item.decision}</Pill>}
        {item.status && <Pill tone={item.tone === "busy" ? "agent" : item.tone} busy={item.tone === "busy"}>{item.status}</Pill>}
        {more && <span className="open-mark"><Icon name="chevron" size={14} /></span>}
      </span>
      <span className="fig num">{item.seconds !== undefined && seconds(item.seconds)}</span>
      <span className="fig num">{item.tokens !== undefined && count(item.tokens)}</span>
      <span className="fig num">{item.cost !== undefined && (item.cost === null ? "unknown" : money(item.cost))}</span>
    </span>
  );
  if (!more) return <li className={`entry of-${item.kind}`}>{head}</li>;
  return (
    <li className={`entry of-${item.kind}`}>
      <details>
        <summary>{head}</summary>
        <div className="stack entry-body" style={{ "--gap": "12px" } as React.CSSProperties}>
          {call && (
            <>
              <Outside from="Written by the agent" cut={call.arguments.cut}><Data value={call.arguments.value} /></Outside>
              {call.result && (
                <Outside from={`Returned by ${call.tool_id}`} cut={call.result.cut}><Data value={call.result.value} /></Outside>
              )}
              {item.lines.length > 1 && (
                <ol className="small muted">
                  {item.lines.map((line, index) => (
                    <li key={index}><span className="num">{clock(line.at)}</span> {line.text}</li>
                  ))}
                </ol>
              )}
            </>
          )}
          {handoff && <Outside from="Written by the agent" cut={handoff.body.cut}><Data value={handoff.body.value} /></Outside>}
        </div>
      </details>
    </li>
  );
}
