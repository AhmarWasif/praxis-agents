import assert from "node:assert/strict";
import { test } from "node:test";
import { graph, travelled } from "../../lib/graph.ts";
import { highlight } from "../../lib/highlight.ts";

const field = (name: string) => ({ name, type: "string", description: name, allowed_values: [], required: true });
const role = (id: string, ...tools: string[]) =>
  ({ id, goal: id, responsibilities: [], instructions: "", requirement_ids: [], tools, handoff_fields: [field(`${id}_found`)] });
const workflow = (orchestration: object, ...ids: string[]) =>
  ({ name: "W", input_fields: [field("number")], output_fields: [field("report")], roles: ids.map((id) => role(id, "t.read")), orchestration }) as any;
const ORDER = workflow({ pattern: "sequential", steps: ["b", "a"] }, "a", "b");
const team = (n: number) => {
  const specialists = Array.from({ length: n }, (_, i) => `s${i}`);
  return workflow({ pattern: "coordinator", coordinator: "lead", specialists, required_specialists: ["s0"] }, "lead", ...specialists);
};

test("a sequence has exactly its own handoffs, in the order it runs", () => {
  const { nodes, edges } = graph(ORDER);
  assert.deepEqual(nodes.map((n) => n.id), ["input", "b", "a", "output"]);
  assert.deepEqual(edges.map((e) => e.id), ["start", "handoff:b:a", "finish"]);
  assert.deepEqual(edges[1]!.label!.fields.map((f) => f.name), ["b_found"]);
});

test("specialists are connected to the coordinator only", () => {
  const { nodes, edges } = graph(team(3));
  const links = edges.filter((e) => e.kind === "task" || e.kind === "report");
  assert.equal(links.length, 6);
  assert.ok(links.every((e) => e.from === "agent:lead" || e.to === "agent:lead"));
  assert.deepEqual(nodes.filter((n) => n.id.startsWith("s")).map((n) => n.position), [
    "Specialist, required", "Specialist, optional", "Specialist, optional",
  ]);
});

test("nothing overlaps or leaves the picture", () => {
  for (const each of [ORDER, ...[1, 2, 3, 4, 5, 8].map(team)]) {
    for (const live of [false, true]) {
      const { nodes, width, height } = graph(each, live);
      for (const a of nodes) {
        assert.ok(a.x >= 0 && a.y >= 0 && a.x + a.w <= width && a.y + a.h <= height, a.id);
        for (const b of nodes) {
          const apart = a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y;
          assert.ok(a === b || apart, `${a.id} and ${b.id}`);
        }
      }
    }
  }
});

test("only recorded handoffs light a line", () => {
  const event = (sequence: number, type: string, from: string | null, details = {}) => ({ sequence, type, role: from, details }) as any;
  const events = [
    event(1, "run_started", null),
    event(2, "handoff_recorded", "lead", { kind: "delegate", to_role: "s1" }),
    event(3, "tool_call_completed", "s1"),
    event(4, "handoff_recorded", "s1", { kind: "handoff", to_role: "lead" }),
  ];
  const used = travelled(team(2), events);
  assert.deepEqual([...used], [["start", 1], ["task:s1", 2], ["report:s1", 4]]);
  const known = new Set(graph(team(2)).edges.map((e) => e.id));
  assert.ok([...used.keys()].every((id) => known.has(id)));
  assert.deepEqual([...travelled(ORDER, [event(1, "handoff_recorded", "b", { kind: "handoff", to_role: "a" })]).keys()], ["handoff:b:a"]);
});

test("a quote is marked where it stands, or not at all", () => {
  const marked = (text: string, ...quotes: string[]) =>
    highlight(text, quotes).map((p) => (p.quoted ? `[${p.text}]` : p.text)).join("");
  assert.equal(marked("Read it.\nNever guess (ever).", "Never guess (ever)."), "Read it.\n[Never guess (ever).]");
  assert.equal(marked("One line\nbreak here", "line break"), "One [line\nbreak] here");
  assert.equal(marked("abcdef", "abcd", "cdef", "cd"), "[abcd][ef]");
  assert.equal(marked("Something else", "not there"), "Something else");
});
