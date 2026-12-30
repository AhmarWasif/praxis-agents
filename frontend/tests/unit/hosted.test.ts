import assert from "node:assert/strict";
import { test } from "node:test";
import { MAX_HOSTED_BYTES, newGuest, passOnHosted } from "../../lib/gateway.ts";
import { readHosted, type Visitor } from "../../lib/hosted.ts";

const [OWNER_KEY, DEMO_KEY] = ["o".repeat(40), "d".repeat(40)];
const ENV = {
  PRAXIS_ORIGIN: "https://praxis.example",
  PRAXIS_API_URL: "https://api.example", PRAXIS_API_KEY: OWNER_KEY,
  PRAXIS_DEMO_URL: "https://demo.example", PRAXIS_DEMO_KEY: DEMO_KEY,
  SUPABASE_URL: "https://project.example", SUPABASE_PUBLISHABLE_KEY: "sb_publishable_x",
};
const HOSTED = readHosted(ENV)!;
const OWN = { host: "praxis.example", origin: "https://praxis.example" };
const GUEST: Visitor = { guest: "guest-session" };
const SIGNED_IN: Visitor = { token: "sign-in-token" };

function ask(
  method: string, path: string, visitor: Visitor | null,
  { headers = OWN as Record<string, string>, body, replies = [200] as (number | "lost")[] } = {} as {
    headers?: Record<string, string>; body?: BodyInit; replies?: (number | "lost")[];
  },
) {
  const seen: { url: string; headers: Headers }[] = [];
  const send = (async (url: string, init: RequestInit) => {
    seen.push({ url, headers: new Headers(init.headers) });
    const status = replies[Math.min(seen.length, replies.length) - 1]!;
    if (status === "lost") throw new Error("no reply");
    return new Response('{"ok":true}', { status });
  }) as unknown as typeof fetch;
  const request = new Request(`https://praxis.example/api${path}`, { method, headers, body });
  return { seen, reply: passOnHosted(request, HOSTED, visitor, send, [1, 1]) };
}

test("a guest only ever reaches the demo, the owner only the owner's API", async () => {
  const guest = ask("GET", "/projects", GUEST);
  assert.equal((await guest.reply).status, 200);
  assert.equal(guest.seen[0]!.url, "https://demo.example/projects");
  assert.deepEqual(Object.fromEntries(guest.seen[0]!.headers), { "x-praxis-gateway": DEMO_KEY, "x-praxis-guest": "guest-session" });
  const owner = ask("GET", "/projects", SIGNED_IN);
  await owner.reply;
  assert.equal(owner.seen[0]!.url, "https://api.example/projects");
  assert.deepEqual(Object.fromEntries(owner.seen[0]!.headers), { "x-praxis-gateway": OWNER_KEY, authorization: "Bearer sign-in-token" });
});

test("what a browser sends cannot replace the session", async () => {
  const headers = { ...OWN, "x-praxis-guest": "other", "x-praxis-gateway": "x", authorization: "Bearer y", cookie: "a=b" };
  const { seen, reply } = ask("POST", "/projects", GUEST, { headers, body: "{}" });
  await reply;
  const sent = seen[0]!.headers;
  assert.deepEqual([sent.get("x-praxis-guest"), sent.get("x-praxis-gateway"), sent.get("authorization"), sent.get("cookie")], ["guest-session", DEMO_KEY, null, null]);
});

test("no session, another address, another site or an unknown route: nothing is sent", async () => {
  const cases: [string, string, Visitor | null, Record<string, string>, number][] = [
    ["GET", "/projects", null, OWN, 401],
    ["GET", "/projects", GUEST, { host: "praxis-git-branch.vercel.app" }, 403],
    ["POST", "/projects", GUEST, { host: OWN.host }, 403],
    ["POST", "/projects", GUEST, { ...OWN, origin: "http://praxis.example" }, 403],
    ["POST", "/projects", GUEST, { ...OWN, origin: "https://evil.example" }, 403],
    ["POST", "/projects", GUEST, { ...OWN, "sec-fetch-site": "cross-site" }, 403],
    ["POST", "/guest-sessions", GUEST, OWN, 404],
    ["POST", "/runs", SIGNED_IN, OWN, 404],
  ];
  for (const [method, path, visitor, headers, status] of cases) {
    const { seen, reply } = ask(method, path, visitor, { headers });
    assert.deepEqual([(await reply).status, seen.length], [status, 0], `${method} ${path}`);
  }
});

test("a read waits for a sleeping backend, a change is sent once", async () => {
  const read = ask("GET", "/projects", GUEST, { replies: [502, "lost", 200] });
  assert.deepEqual([(await read.reply).status, read.seen.length], [200, 3]);
  const never = ask("GET", "/projects", GUEST, { replies: [502] });
  assert.deepEqual([await (await never.reply).json(), never.seen.length], [{ error: "api_unreachable" }, 3]);
  for (const outcome of [502, "lost"] as const) {
    const change = ask("POST", "/approvals/a/decision", SIGNED_IN, { body: "{}", replies: [outcome] });
    assert.deepEqual([await (await change.reply).json(), change.seen.length], [{ error: "api_reply_lost" }, 1]);
  }
});

test("a body that Vercel would refuse is refused with a reason", async () => {
  const { seen, reply } = ask("POST", "/projects/1/documents", SIGNED_IN, { body: new Uint8Array(MAX_HOSTED_BYTES + 1) });
  assert.deepEqual([await (await reply).json(), seen.length], [{ error: "too_large", megabytes: 4 }, 0]);
});

test("a new session: the demo is woken first and asked once", async () => {
  const seen: string[] = [];
  const demo = (health: number[], made: number, answer: object) =>
    (async (url: string) => {
      seen.push(new URL(url).pathname);
      return url.endsWith("/health") ? new Response("{}", { status: health.shift() ?? 200 }) : Response.json(answer, { status: made });
    }) as unknown as typeof fetch;
  assert.equal(await newGuest(HOSTED, demo([502, 502], 201, { session: "s" }), [1, 1]), "s");
  assert.deepEqual(seen, ["/health", "/health", "/health", "/guest-sessions"]);
  const full = (await newGuest(HOSTED, demo([], 503, { error: "demo_full" }), [1])) as Response;
  assert.deepEqual(await full.json(), { error: "demo_full" });
  seen.length = 0;
  const lost = (await newGuest(HOSTED, demo([], 500, {}), [1])) as Response;
  assert.deepEqual([await lost.json(), seen.length], [{ error: "demo_unavailable" }, 2]);
});

test("the public site does not start half configured", () => {
  for (const name of Object.keys(ENV)) assert.equal(readHosted({ ...ENV, [name]: "" }), null, name);
  for (const [name, value] of [
    ["PRAXIS_API_URL", "http://api.example"],
    ["PRAXIS_API_URL", "https://api.example/path"],
    ["PRAXIS_API_URL", "https://a@evil.example"],
    ["PRAXIS_API_URL", ENV.PRAXIS_DEMO_URL],
    ["PRAXIS_API_KEY", DEMO_KEY],
    ["PRAXIS_DEMO_KEY", "short"],
    ["SUPABASE_PUBLISHABLE_KEY", "sb_secret_x"],
    ["SUPABASE_PUBLISHABLE_KEY", "eyJhbGciOi"],
  ] as const) assert.equal(readHosted({ ...ENV, [name]: value }), null, `${name}=${value}`);
});
