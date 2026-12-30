/** Where everything in the picture of a workflow stands. It is computed from
 * the configuration that runs, and from nothing else: every line here is a
 * handoff the runtime can make.
 */

import type { Schemas } from "./api.ts";

type Workflow = Schemas["WorkflowConfig"];
type Role = Schemas["RoleDefinition"];
type Field = Schemas["FieldSpec"];

export const INPUT = "input";
export const OUTPUT = "output";

export interface GraphNode {
  id: string; // a role's ID, INPUT or OUTPUT
  key: string;
  kind: "agent" | "input" | "output";
  position: string;
  x: number;
  y: number;
  w: number;
  h: number;
  role?: Role;
  fields: Field[];
}

export interface GraphEdge {
  id: string;
  kind: "start" | "handoff" | "task" | "report" | "finish";
  from: string;
  to: string;
  path: string;
  label?: { x: number; y: number; side: "left" | "right" | "middle"; text: string; fields: Field[] };
}

export interface Graph {
  nodes: GraphNode[];
  edges: GraphEdge[];
  width: number;
  height: number;
}

export const SHOWN_FIELDS = 4;
const AGENT = 240;
const TERMINAL = 160;
const PAD = 14;

const agentHeight = (role: Role, live: boolean) =>
  126 + Math.max(1, role.tools.length) * 32 + (live ? 38 : 0);
const terminalHeight = (fields: Field[]) =>
  54 + Math.min(fields.length, SHOWN_FIELDS + 1) * 21;

/** ``live`` leaves room for what each agent is doing. */
export function graph(workflow: Workflow, live = false): Graph {
  const { orchestration, input_fields, output_fields } = workflow;
  const find = (id: string) => workflow.roles.find((role) => role.id === id)!;
  const agent = (id: string, position: string, x: number, y: number): GraphNode => {
    const role = find(id);
    return { id, key: `agent:${id}`, kind: "agent", position, x, y, w: AGENT, h: agentHeight(role, live), role, fields: role.handoff_fields };
  };
  const terminal = (kind: "input" | "output", x: number, y: number): GraphNode => {
    const fields = kind === "input" ? input_fields : output_fields;
    return { id: kind, key: kind, kind, position: kind, x, y, w: TERMINAL, h: terminalHeight(fields), fields };
  };
  return orchestration.pattern === "sequential"
    ? inOrder(orchestration.steps, agent, terminal)
    : coordinated(orchestration, agent, terminal);
}

type MakeAgent = (id: string, position: string, x: number, y: number) => GraphNode;
type MakeTerminal = (kind: "input" | "output", x: number, y: number) => GraphNode;

/** From the right side of one to the left side of the next. */
function across(a: GraphNode, b: GraphNode): string {
  const [x1, y1, x2, y2] = [a.x + a.w, a.y + a.h / 2, b.x - 5, b.y + b.h / 2];
  const bend = (x2 - x1) / 2;
  return `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
}

function inOrder(steps: string[], agent: MakeAgent, terminal: MakeTerminal): Graph {
  const nodes = [terminal("input", 0, 0), ...steps.map((id, i) => agent(id, `Step ${i + 1}`, 0, 0)), terminal("output", 0, 0)];
  const middle = PAD + Math.max(...nodes.map((n) => n.h)) / 2;
  let x = PAD;
  nodes.forEach((node, index) => {
    node.x = x;
    node.y = middle - node.h / 2;
    const between = node.kind === "agent" && nodes[index + 1]?.kind === "agent";
    x += node.w + (between ? 148 : 56);
  });
  const edges = nodes.slice(1).map((to, index): GraphEdge => {
    const from = nodes[index]!;
    const handoff = from.kind === "agent" && to.kind === "agent";
    return {
      id: handoff ? `handoff:${from.id}:${to.id}` : from.kind === "input" ? "start" : "finish",
      kind: handoff ? "handoff" : from.kind === "input" ? "start" : "finish",
      from: from.key,
      to: to.key,
      path: across(from, to),
      ...(handoff && {
        label: { x: (from.x + from.w + to.x) / 2 - 3, y: middle, side: "middle" as const, text: "", fields: from.fields },
      }),
    };
  });
  return { nodes, edges, width: x - 56 + PAD, height: middle * 2 };
}

const GAP = 30;
const DROP = 192; // room for the curves and for what is reported back

function coordinated(
  { coordinator, specialists, required_specialists: required }: Extract<Workflow["orchestration"], { pattern: "coordinator" }>,
  agent: MakeAgent,
  terminal: MakeTerminal,
): Graph {
  const row = specialists.length * AGENT + (specialists.length - 1) * GAP;
  const top = TERMINAL * 2 + AGENT + 2 * 78;
  const width = Math.max(row + 2 * 40, top) + 2 * PAD;
  const centre = width / 2;
  const lead = agent(coordinator, "Coordinator", centre - AGENT / 2, 0);
  const input = terminal("input", centre - AGENT / 2 - 78 - TERMINAL, 0);
  const output = terminal("output", centre + AGENT / 2 + 78, 0);
  const middle = PAD + Math.max(lead.h, input.h, output.h) / 2;
  for (const node of [lead, input, output]) node.y = middle - node.h / 2;
  const from = lead.y + lead.h;
  const to = Math.max(from, output.y + output.h - 70, input.y + input.h - 70) + DROP;

  const edges: GraphEdge[] = [
    { id: "start", kind: "start", from: input.key, to: lead.key, path: across(input, lead) },
    { id: "finish", kind: "finish", from: lead.key, to: output.key, path: across(lead, output) },
  ];
  const nodes = [input, lead, output];
  const ports = specialists.length * 2;
  specialists.forEach((id, index) => {
    const node = agent(id, required.includes(id) ? "Specialist, required" : "Specialist, optional", centre - row / 2 + index * (AGENT + GAP), to);
    nodes.push(node);
    const at = node.x + node.w / 2;
    // What comes back runs on the outer side, where there is room to name it.
    const left = at < centre - 1;
    const port = (n: number) => lead.x + 28 + ((lead.w - 56) * n) / (ports - 1);
    const [taskPort, reportPort] = left ? [port(index * 2 + 1), port(index * 2)] : [port(index * 2), port(index * 2 + 1)];
    const [taskAt, reportAt] = left ? [at + 26, at - 26] : [at - 26, at + 26];
    const curve = (x1: number, y1: number, x2: number, y2: number) => {
      const bend = (y2 - y1) * 0.55;
      return `M${x1} ${y1}C${x1} ${y1 + bend} ${x2} ${y2 - bend} ${x2} ${y2}`;
    };
    edges.push(
      { id: `task:${id}`, kind: "task", from: lead.key, to: node.key, path: curve(taskPort, from, taskAt, to - 5) },
      {
        id: `report:${id}`, kind: "report", from: node.key, to: lead.key, path: curve(reportAt, to, reportPort, from + 5),
        label: { x: left ? reportAt - 12 : reportAt + 12, y: to - 12, side: left ? "left" : "right", text: "Reports back", fields: node.fields },
      },
    );
  });
  return { nodes, edges, width, height: to + Math.max(...nodes.slice(3).map((n) => n.h)) + PAD };
}

type Event = Schemas["EventView"];

/** The line that an event travelled along, if it is a handoff. */
export function edgeOf(workflow: Workflow, event: Event): string | null {
  const { type, role, details } = event;
  if (type === "run_started") return "start";
  if (type === "run_succeeded") return "finish";
  if (type !== "handoff_recorded") return null;
  if (workflow.orchestration.pattern === "sequential") return `handoff:${role}:${details.to_role}`;
  return details.kind === "delegate" ? `task:${details.to_role}` : `report:${role}`;
}

/** Each line that was used, with the number of the last event on it. */
export function travelled(workflow: Workflow, events: Event[]): Map<string, number> {
  const used = new Map<string, number>();
  for (const event of events) {
    const edge = edgeOf(workflow, event);
    if (edge) used.set(edge, event.sequence);
  }
  return used;
}
