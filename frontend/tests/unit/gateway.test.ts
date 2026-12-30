import assert from "node:assert/strict";
import { test } from "node:test";
import {
  isLocalHost,
  MAX_BODY_BYTES,
  passOn,
  readSettings,
} from "../../lib/gateway.ts";

const TOKEN = "t".repeat(40);
const SETTINGS = { token: TOKEN, url: "http://127.0.0.1:8000" };
const OWN = { host: "127.0.0.1:3000", origin: "http://127.0.0.1:3000" };

function ask(
  method: string,
  path: string,
  headers: Record<string, string> = OWN,
  body?: BodyInit,
) {
  const seen: { url: string; init: RequestInit }[] = [];
  const send = (async (url: string, init: RequestInit) => {
    seen.push({ url, init });
    return new Response('{"ok":true}', {
      headers: { "set-cookie": "a=b", "content-type": "text/html" },
    });
  }) as unknown as typeof fetch;
  const request = new Request(`http://127.0.0.1:3000/api${path}`, {
    method,
    headers,
    body,
  });
  return { seen, reply: passOn(request, SETTINGS, send) };
}

test("a read is passed on with the token, which stays on the server", async () => {
  const { seen, reply } = ask("GET", "/runs/abc-1/events?after=3");
  const got = await reply;
  assert.equal(got.status, 200);
  assert.equal(seen[0]!.url, "http://127.0.0.1:8000/runs/abc-1/events?after=3");
  const sent = seen[0]!.init.headers as Headers;
  assert.equal(sent.get("authorization"), `Bearer ${TOKEN}`);
  assert.deepEqual([...sent.keys()], ["authorization"]);
  assert.equal(got.headers.get("set-cookie"), null);
  assert.equal(got.headers.get("content-type"), "application/json");
  assert.ok(!JSON.stringify([...got.headers]).includes(TOKEN));
});

test("only listed routes are passed on", async () => {
  for (const [method, path] of [
    ["POST", "/runs"], // developer mode
    ["GET", "/openapi.json"],
    ["GET", "/docs"],
    ["DELETE", "/projects/1"],
    ["GET", "/projects/../docs"],
    ["GET", "/projects/%2e%2e/docs"],
    ["GET", "/projects/1/"],
    ["GET", "//evil.example/projects"],
    ["PUT", "/projects/1/briefs"],
  ] as const) {
    const { seen, reply } = ask(method, path);
    assert.deepEqual([(await reply).status, seen.length], [404, 0], path);
  }
});

test("a change must come from a page of this app", async () => {
  const cases: Record<string, string>[] = [
    { host: OWN.host },
    { host: OWN.host, origin: "null" },
    { host: OWN.host, origin: "http://evil.example" },
    { host: OWN.host, origin: "http://127.0.0.1:4000" },
    { host: OWN.host, origin: "https://127.0.0.1:3000" },
    { ...OWN, "sec-fetch-site": "cross-site" },
  ];
  for (const headers of cases) {
    const { seen, reply } = ask("POST", "/approvals/a/decision", headers, "{}");
    assert.deepEqual([(await reply).status, seen.length], [403, 0]);
  }
  const { seen, reply } = ask("POST", "/approvals/a/decision", OWN, "{}");
  assert.deepEqual([(await reply).status, seen.length], [200, 1]);
});

test("another host name is refused, also for reading", async () => {
  for (const host of ["evil.example", "127.0.0.1.evil.example", "10.0.0.2:3000"]) {
    const { seen, reply } = ask("GET", "/projects", { host });
    assert.deepEqual([(await reply).status, seen.length], [403, 0]);
  }
  assert.ok(isLocalHost("localhost:3000") && !isLocalHost(null));
});

test("a body that is too large is not sent", async () => {
  const body = new Uint8Array(MAX_BODY_BYTES + 1);
  const { seen, reply } = ask("POST", "/projects/1/documents", OWN, body);
  assert.deepEqual([(await reply).status, seen.length], [413, 0]);
});

test("a lost reply is reported and never sent twice", async () => {
  let calls = 0;
  const broken = (async () => {
    calls += 1;
    throw new Error(`secret ${TOKEN}`);
  }) as unknown as typeof fetch;
  const request = new Request("http://127.0.0.1:3000/api/approvals/a/decision", {
    method: "POST",
    headers: OWN,
    body: "{}",
  });
  const reply = await passOn(request, SETTINGS, broken);
  assert.deepEqual(await reply.json(), { error: "api_reply_lost" });
  assert.deepEqual([reply.status, calls], [502, 1]);
});

test("the token is never sent to another machine", () => {
  const env = (url?: string, token = TOKEN) =>
    readSettings({ PRAXIS_API_TOKEN: token, PRAXIS_API_URL: url });
  assert.deepEqual(env(), SETTINGS);
  for (const url of [
    "http://evil.example:8000",
    "http://127.0.0.1:8000@evil.example",
    "https://127.0.0.1:8000/x",
  ]) {
    assert.equal(env(url), null);
  }
  assert.equal(env(undefined, "short"), null);
});
