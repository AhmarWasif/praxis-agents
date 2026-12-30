"use client";

import { useEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from "react";
import { Icon } from "@/components/icons";
import { useServer } from "@/components/shell";
import { Button } from "@/components/ui";
import type { Schemas } from "@/lib/api";
import { graph, SHOWN_FIELDS, type GraphEdge, type GraphNode } from "@/lib/graph";
import { initials, roleName, spaced } from "@/lib/names";
import type { RoleActivity } from "@/lib/timeline";

type Workflow = Schemas["WorkflowConfig"];

interface Props {
  workflow: Workflow;
  /** A role's ID, "input" or "output". */
  selected?: string | null;
  onSelect?: (id: string) => void;
  /** Only for a run: what each agent does, which lines were used, and the
   * handoffs that arrived while this page was open. */
  activity?: Record<string, RoleActivity>;
  used?: Map<string, number>;
  fresh?: Map<string, number>;
}

const ZOOMS = [0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.15, 1.3, 1.5];

/** The workflow as it runs, drawn from its configuration. It is looked at and
 * selected in, not edited: a change goes through a new, reviewed version.
 */
export function Canvas({ workflow, selected, onSelect, activity, used, fresh }: Props) {
  const live = !!activity;
  const { nodes, edges, width, height } = useMemo(() => graph(workflow, live), [workflow, live]);
  const view = useRef<HTMLDivElement>(null);
  const [fit, setFit] = useState(0.8);
  const [chosen, setChosen] = useState<number | null>(null);
  const zoom = chosen ?? fit;

  useEffect(() => {
    const box = view.current!;
    const measure = () => {
      const scale = Math.min((box.clientWidth - 32) / width, (box.clientHeight - 28) / height, 1.1);
      setFit(Math.max(0.5, Math.round(scale * 100) / 100)); // smaller could not be read; it scrolls
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, [width, height]);

  const step = (up: boolean) =>
    setChosen((up ? ZOOMS.find((z) => z > zoom + 0.01) : ZOOMS.findLast((z) => z < zoom - 0.01)) ?? zoom);
  const near = selected && nodes.find((node) => node.id === selected)?.key;
  const name = (key: string) => {
    const node = nodes.find((n) => n.key === key)!;
    return node.kind === "agent" ? roleName(node.id) : node.kind === "input" ? "The input" : "the output";
  };

  return (
    <figure className="canvas" aria-label={`Workflow ${workflow.name}`}>
      <div className="canvas-bar">
        <h2 className="wrap-any">{workflow.name}</h2>
        <div className="legend" aria-hidden>
          <span><i className="agent" /> Agent</span>
          <span><i /> Needs your approval each time</span>
        </div>
        <div className="canvas-tools" role="group" aria-label="Zoom">
          <Button small className="icon-only" aria-label="Zoom out" disabled={zoom <= ZOOMS[0]!} onClick={() => step(false)}><Icon name="minus" size={16} /></Button>
          <output aria-label="Zoom level">{Math.round(zoom * 100)}%</output>
          <Button small className="icon-only" aria-label="Zoom in" disabled={zoom >= ZOOMS.at(-1)!} onClick={() => step(true)}><Icon name="plus" size={16} /></Button>
          <Button small className="icon-only" aria-label="Fit to view" onClick={() => setChosen(null)}><Icon name="fit" size={16} /></Button>
        </div>
      </div>
      <div className="canvas-view" ref={view} tabIndex={0} role="group" aria-label="Workflow canvas, scrollable"
        style={{ "--drawn": `${Math.round(height + 50)}px` } as CSSProperties} {...usePan()}>
        <div className="canvas-room">
          <div className="canvas-size" style={{ width: width * zoom, height: height * zoom }}>
            <div className="canvas-plane" style={{ width, height, transform: `scale(${zoom})` }}>
              <svg width={width} height={height} className={live ? "live" : ""} aria-hidden>
                <defs>
                  {["", "on"].map((on) => (
                    <marker key={on} id={`tip${on}`} viewBox="0 0 10 10" refX="7" refY="5" markerWidth="11" markerHeight="11" markerUnits="userSpaceOnUse" orient="auto-start-reverse">
                      <path d="M2 1.5 7.5 5 2 8.5" className={`edge-tip ${on}`} />
                    </marker>
                  ))}
                </defs>
                {edges.map((edge) => {
                  const close = near === edge.from || near === edge.to;
                  const was = used?.has(edge.id);
                  return (
                    <path key={edge.id} d={edge.path} data-edge={edge.id} markerEnd={`url(#tip${close || was ? "on" : ""})`}
                      className={`edge ${edge.kind} ${was ? "used" : ""} ${near ? (close ? "near" : live ? "" : "dim") : ""}`} />
                  );
                })}
                {/* Runs along a line once a handoff on it was recorded. */}
                {edges.map((edge) => fresh?.has(edge.id) && (
                  <path key={`${edge.id}:${fresh.get(edge.id)}`} d={edge.path} pathLength={1} className="packet" data-packet={edge.id} />
                ))}
              </svg>
              {edges.map((edge) => edge.label && <Label key={edge.id} edge={edge} />)}
              {nodes.map((node) => (
                <Node key={node.key} node={node} pressed={selected === node.id} onSelect={onSelect} doing={activity?.[node.id]} />
              ))}
            </div>
          </div>
        </div>
      </div>
      <ul className="sr">
        {edges.map((edge) => (
          <li key={edge.id}>
            {name(edge.from)} {VERB[edge.kind]} {name(edge.to)}
            {edge.label && `: ${edge.label.fields.map((f) => spaced(f.name)).join(", ")}`}
          </li>
        ))}
      </ul>
    </figure>
  );
}

const VERB: Record<GraphEdge["kind"], string> = {
  start: "starts", handoff: "hands off to", task: "gives tasks to", report: "reports back to", finish: "produces",
};

function Label({ edge }: { edge: GraphEdge }) {
  const { x, y, side, text, fields } = edge.label!;
  return (
    <span className={`edge-label ${side}`} style={{ left: x, top: y }} aria-hidden>
      {text && <span className="edge-text">{text}</span>}
      {fields.slice(0, SHOWN_FIELDS).map((field) => <em key={field.name}>{spaced(field.name)}</em>)}
      {fields.length > SHOWN_FIELDS && <span>+{fields.length - SHOWN_FIELDS} more</span>}
    </span>
  );
}

function Node({ node, pressed, onSelect, doing }: {
  node: GraphNode; pressed: boolean; onSelect?: (id: string) => void; doing?: RoleActivity;
}) {
  const style = { left: node.x, top: node.y, width: node.w, height: node.h };
  const content = node.role ? <Agent node={node} doing={doing} /> : <Terminal node={node} />;
  const names = `node ${node.role ? doing?.state ?? "" : "terminal"}`;
  if (!onSelect) return <div className={names} style={style} data-role={node.id}>{content}</div>;
  return (
    <button type="button" className={names} style={style} data-role={node.id} aria-pressed={pressed} onClick={() => onSelect(node.id)}>
      {content}
    </button>
  );
}

function Terminal({ node }: { node: GraphNode }): ReactNode {
  const more = node.fields.length - SHOWN_FIELDS;
  return (
    <>
      <span className="terminal-head"><Icon name={node.kind === "input" ? "input" : "output"} size={16} />{node.kind === "input" ? "Input" : "Output"}</span>
      <span role="list">
        {node.fields.slice(0, SHOWN_FIELDS).map((field) => (
          <span role="listitem" key={field.name} className="muted" style={{ display: "block", lineHeight: "21px" }}>{spaced(field.name)}</span>
        ))}
        {more > 0 && <span role="listitem" className="muted">+{more} more</span>}
      </span>
    </>
  );
}

function Agent({ node, doing }: { node: GraphNode; doing?: RoleActivity }) {
  const role = node.role!;
  const server = useServer();
  return (
    <>
      <span className="node-head">
        <span className="avatar" aria-hidden>{initials(role.id)}</span>
        <span><strong>{roleName(role.id)}</strong><small>{node.position}</small></span>
      </span>
      <span className="node-goal">{role.goal}</span>
      <span className="node-tools">
        {role.tools.map((id) => {
          const writes = server?.tools.find((tool) => tool.id === id)?.effect === "write";
          return <span key={id} className={`node-tool ${writes ? "write" : ""}`} title={writes ? `${id}: every use needs your approval` : id}><Icon name={writes ? "runs" : "tool"} size={14} />{id.split(".").at(-1)}</span>;
        })}
        {!role.tools.length && <span className="node-tool none">No tools</span>}
      </span>
      {doing && <span className="node-state">{doing.note}</span>}
    </>
  );
}

/** Moves the view by dragging its background. Scrolling and keys work too. */
function usePan() {
  const from = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  return {
    onPointerDown(event: PointerEvent<HTMLDivElement>) {
      const box = event.currentTarget;
      if (event.pointerType !== "mouse" || event.button || (event.target as Element).closest("button")) return;
      from.current = { x: event.clientX, y: event.clientY, left: box.scrollLeft, top: box.scrollTop };
      box.setPointerCapture(event.pointerId);
      box.classList.add("moving");
    },
    onPointerMove(event: PointerEvent<HTMLDivElement>) {
      if (!from.current) return;
      event.currentTarget.scrollLeft = from.current.left + from.current.x - event.clientX;
      event.currentTarget.scrollTop = from.current.top + from.current.y - event.clientY;
    },
    onLostPointerCapture(event: PointerEvent<HTMLDivElement>) {
      from.current = null;
      event.currentTarget.classList.remove("moving");
    },
  };
}
