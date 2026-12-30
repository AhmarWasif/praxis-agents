/**
 * The only way from the browser to the Praxis API.
 *
 * The API token is added here, on the server, and never leaves it. A request is
 * passed on only if it is for one of the routes below, was sent to this machine
 * by name, and, if it changes something, came from one of this app's own pages.
 */

import { isThisSite, type Hosted, type Visitor } from "./hosted.ts";

const ID = "[0-9a-fA-F-]{1,64}";

/** Every route the app uses. Anything else is refused, also if the API has it. */
const ROUTES: readonly [method: string, path: string][] = [
  ["GET", "/server"],
  ["GET", "/spending"],
  ["GET", "/demo"], // only the scripted backend has it
  ["GET", "/projects"],
  ["POST", "/projects"],
  ["GET", "/projects/:id"],
  ["GET", "/projects/:id/documents/:id"],
  ["POST", "/projects/:id/documents"],
  ["POST", "/projects/:id/documents/text"],
  ["PUT", "/projects/:id/sources"],
  ["GET", "/projects/:id/briefs"],
  ["POST", "/projects/:id/briefs"],
  ["GET", "/projects/:id/workflow-versions"],
  ["GET", "/projects/:id/runs"],
  ["GET", "/briefs/:id"],
  ["POST", "/briefs/:id/decisions"],
  ["POST", "/briefs/:id/confirm"],
  ["POST", "/briefs/:id/designs"],
  ["GET", "/design-tasks/:id"],
  ["GET", "/design-tasks/:id/events"],
  ["GET", "/workflow-versions/:id"],
  ["POST", "/workflow-versions/:id/edits/check"],
  ["POST", "/workflow-versions/:id/edits"],
  ["POST", "/workflow-versions/:id/approve"],
  ["POST", "/workflow-versions/:id/runs"],
  ["GET", "/runs/:id"],
  ["GET", "/runs/:id/events"],
  ["GET", "/runs/:id/trace"],
  ["GET", "/runs/:id/approvals"],
  ["POST", "/approvals/:id/decision"],
];
const PATTERNS = ROUTES.map(
  ([method, path]) =>
    [method, new RegExp(`^${path.replaceAll(":id", ID)}$`)] as const,
);

/** The largest document the API takes. It checks again. */
export const MAX_BODY_BYTES = 5_000_000;

export function isAllowed(method: string, path: string): boolean {
  return PATTERNS.some(([m, pattern]) => m === method && pattern.test(path));
}

/** Host names a browser on this machine uses. Stops DNS rebinding. */
export function isLocalHost(host: string | null): boolean {
  return host !== null && /^(127\.0\.0\.1|localhost)(:\d{1,5})?$/.test(host);
}

/** True if a page of this app sent it. A form or script elsewhere cannot. */
export function isOwnPage(
  headers: Headers,
  origin = `http://${headers.get("host")}`,
): boolean {
  const site = headers.get("sec-fetch-site");
  return (
    headers.get("origin") === origin &&
    (site === null || site === "same-origin")
  );
}

export interface GatewaySettings {
  token: string;
  url: string;
}

export function readSettings(
  env: Record<string, string | undefined>,
): GatewaySettings | null {
  const token = env.PRAXIS_API_TOKEN ?? "";
  const url = env.PRAXIS_API_URL || "http://127.0.0.1:8000";
  // The token must never be sent to another machine, whatever is configured.
  if (token.length < 32 || !/^http:\/\/127\.0\.0\.1:\d{1,5}$/.test(url)) {
    return null;
  }
  return { token, url };
}

export function refuse(status: number, code: string, details: object = {}): Response {
  return Response.json({ error: code, ...details }, { status, headers: SAFE });
}

const SAFE = {
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
};

/** Where one request goes, once it is clear that it may. */
interface Way {
  url: string;
  headers: Record<string, string>;
  maxBytes: number;
  /** Pauses before a read is tried again. A change is never sent twice. */
  pauses: readonly number[];
  timeout: number;
}

/** The app on this machine: one API, one token. */
export async function passOn(
  request: Request,
  settings: GatewaySettings | null,
  send: typeof fetch = fetch,
): Promise<Response> {
  if (!isLocalHost(request.headers.get("host"))) {
    return refuse(403, "local_requests_only");
  }
  return (
    refusal(request, isOwnPage(request.headers)) ??
    (settings
      ? forward(request, send, {
          url: settings.url,
          headers: { authorization: `Bearer ${settings.token}` },
          maxBytes: MAX_BODY_BYTES,
          pauses: [],
          timeout: 60_000,
        })
      : refuse(503, "app_not_configured"))
  );
}

/** What Vercel lets through, with some room. */
export const MAX_HOSTED_BYTES = 4_000_000;
/** A sleeping backend answers 502 until it is awake. */
const WAKING = [1_000, 2_000, 4_000, 6_000];

/** The public site: guests reach the demo, everyone else the owner's API, which
 * checks for itself who they are.
 */
export async function passOnHosted(
  request: Request,
  hosted: Hosted | null,
  visitor: Visitor | null,
  send: typeof fetch = fetch,
  pauses: readonly number[] = WAKING,
): Promise<Response> {
  if (!hosted) return refuse(503, "app_not_configured");
  if (!isThisSite(hosted, request.headers.get("host"))) return refuse(403, "wrong_address");
  const refused = refusal(request, isOwnPage(request.headers, hosted.origin));
  if (refused) return refused;
  if (!visitor) return refuse(401, "not_signed_in");
  return forward(request, send, {
    ...wayTo(hosted, visitor),
    maxBytes: MAX_HOSTED_BYTES,
    pauses,
    timeout: 25_000,
  });
}

function wayTo(hosted: Hosted, visitor: Visitor): Pick<Way, "url" | "headers"> {
  return "guest" in visitor
    ? {
        url: hosted.demo.url,
        headers: { "x-praxis-gateway": hosted.demo.key, "x-praxis-guest": visitor.guest },
      }
    : {
        url: hosted.owner.url,
        headers: { "x-praxis-gateway": hosted.owner.key, authorization: `Bearer ${visitor.token}` },
      };
}

function refusal(request: Request, ownPage: boolean): Response | null {
  if (!isAllowed(request.method, pathOf(request))) return refuse(404, "not_found");
  return request.method === "GET" || ownPage ? null : refuse(403, "not_from_this_app");
}

const pathOf = (request: Request) => new URL(request.url).pathname.replace(/^\/api/, "");

async function forward(request: Request, send: typeof fetch, way: Way): Promise<Response> {
  const path = pathOf(request);
  const reads = request.method === "GET";
  let body: Uint8Array<ArrayBuffer> | undefined;
  if (!reads) {
    const read = await readBody(request, way.maxBytes);
    if (!read) return refuse(413, "too_large", { megabytes: way.maxBytes / 1_000_000 });
    body = read;
  }
  const headers = new Headers(way.headers);
  for (const name of ["content-type", "x-file-name"]) {
    const value = request.headers.get(name);
    if (value && !reads) headers.set(name, value);
  }
  for (const pause of [0, ...(reads ? way.pauses : [])]) {
    if (pause) await new Promise((resolve) => setTimeout(resolve, pause));
    try {
      const reply = await send(way.url + path + (reads ? new URL(request.url).search : ""), {
        method: request.method,
        headers,
        body,
        redirect: "error",
        cache: "no-store",
        signal: AbortSignal.timeout(way.timeout),
      });
      // From the host, not from Praxis, which has no such reply.
      if (reply.status === 502) continue;
      // Only data is passed on: no header of the API, and never a page.
      return new Response(await reply.arrayBuffer(), {
        status: reply.status,
        headers: { ...SAFE, "content-type": "application/json" },
      });
    } catch {
      // Tried again, if it only reads.
    }
  }
  // For a change, nobody knows whether it was received. It is not repeated.
  return refuse(502, reads ? "api_unreachable" : "api_reply_lost");
}

/** Asks for a new demo session, after waking the demo with a harmless read. */
export async function newGuest(
  hosted: Hosted,
  send: typeof fetch = fetch,
  pauses: readonly number[] = WAKING,
): Promise<string | Response> {
  const headers = { "x-praxis-gateway": hosted.demo.key };
  for (const pause of [0, ...pauses]) {
    if (pause) await new Promise((resolve) => setTimeout(resolve, pause));
    const awake = await send(`${hosted.demo.url}/health`, { cache: "no-store", signal: AbortSignal.timeout(25_000) })
      .then((reply) => reply.ok, () => false);
    if (!awake) continue;
    try {
      const reply = await send(`${hosted.demo.url}/guest-sessions`, {
        method: "POST", headers, redirect: "error", cache: "no-store", signal: AbortSignal.timeout(25_000),
      });
      const { session, error } = (await reply.json()) as { session?: unknown; error?: unknown };
      if (reply.ok && typeof session === "string") return session;
      return refuse(503, error === "demo_full" ? "demo_full" : "demo_unavailable");
    } catch {
      break;
    }
  }
  return refuse(503, "demo_unavailable");
}

/** Whether the owner's API takes this person. Null if it does not answer. */
export async function isOwner(
  hosted: Hosted,
  token: string,
  send: typeof fetch = fetch,
): Promise<boolean | null> {
  const { url, headers } = wayTo(hosted, { token });
  for (const pause of [0, ...WAKING]) {
    if (pause) await new Promise((resolve) => setTimeout(resolve, pause));
    try {
      const reply = await send(`${url}/server`, { headers, redirect: "error", cache: "no-store", signal: AbortSignal.timeout(25_000) });
      if (reply.ok) return true;
      if (reply.status === 401 || reply.status === 403) return false;
    } catch {
      // It may be waking up.
    }
  }
  return null;
}

async function readBody(
  request: Request,
  most: number,
): Promise<Uint8Array<ArrayBuffer> | null> {
  const parts: Uint8Array[] = [];
  let size = 0;
  if (request.body) {
    for await (const part of request.body as unknown as AsyncIterable<Uint8Array>) {
      size += part.length;
      if (size > most) return null;
      parts.push(part);
    }
  }
  const whole = new Uint8Array(size);
  let at = 0;
  for (const part of parts) {
    whole.set(part, at);
    at += part.length;
  }
  return whole;
}
