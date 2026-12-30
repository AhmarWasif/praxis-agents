/** Stands in for Supabase Auth and GitHub in the browser tests: the same
 * addresses, a real ES256 signature, a real PKCE check. It signs in whoever
 * the test names, without asking.
 *
 * Usage: node tests/hosted/sign-in-server.ts PORT
 */
import { createHash, generateKeyPairSync, randomUUID, sign } from "node:crypto";
import { createServer, type IncomingMessage } from "node:http";

const port = Number(process.argv[2]);
const base = `http://127.0.0.1:${port}/auth/v1`;
const { privateKey, publicKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
const jwk = { ...publicKey.export({ format: "jwk" }), kid: "test", alg: "ES256", use: "sig" };
const codes = new Map<string, { user: string; challenge: string }>();
const refresh = new Map<string, string>();
let next = { user: randomUUID() as string, lifetime: 3600 };
const counts = { refreshed: 0, signedOut: 0 };

const part = (value: object) => Buffer.from(JSON.stringify(value)).toString("base64url");

function session(user: string) {
  const now = Math.floor(Date.now() / 1000);
  const text = `${part({ alg: "ES256", kid: "test", typ: "JWT" })}.${part({
    iss: base, aud: "authenticated", sub: user, role: "authenticated", is_anonymous: false,
    iat: now, exp: now + next.lifetime, session_id: randomUUID(),
  })}`;
  const signature = sign("sha256", Buffer.from(text), { key: privateKey, dsaEncoding: "ieee-p1363" });
  const again = randomUUID();
  refresh.set(again, user);
  return {
    access_token: `${text}.${signature.toString("base64url")}`, token_type: "bearer", expires_in: next.lifetime,
    expires_at: now + next.lifetime, refresh_token: again,
    user: { id: user, aud: "authenticated", role: "authenticated", app_metadata: {}, user_metadata: {}, created_at: new Date().toISOString() },
  };
}

async function body(request: IncomingMessage) {
  let text = "";
  for await (const piece of request) text += piece;
  return JSON.parse(text || "{}");
}

createServer(async (request, reply) => {
  const url = new URL(request.url!, base);
  const send = (status: number, value: object = {}) =>
    reply.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
  switch (url.pathname) {
    case "/test/next":
      Object.assign(next, await body(request));
      return send(200, counts);
    case "/auth/v1/.well-known/jwks.json":
      return send(200, { keys: [jwk] });
    case "/auth/v1/authorize": {
      if (url.searchParams.get("code_challenge_method")?.toLowerCase() !== "s256") return send(400);
      const code = randomUUID();
      codes.set(code, { user: next.user, challenge: url.searchParams.get("code_challenge")! });
      const back = new URL(url.searchParams.get("redirect_to")!);
      back.searchParams.set("code", code);
      return reply.writeHead(302, { location: back.href }).end();
    }
    case "/auth/v1/token": {
      const given = await body(request);
      if (url.searchParams.get("grant_type") === "refresh_token") {
        const user = refresh.get(given.refresh_token);
        if (!user) return send(400, { error_code: "refresh_token_not_found", msg: "unknown" });
        counts.refreshed++;
        return send(200, session(user));
      }
      const made = codes.get(given.auth_code);
      codes.delete(given.auth_code);
      const proof = createHash("sha256").update(String(given.code_verifier)).digest("base64url");
      if (!made || proof !== made.challenge) return send(400, { error_code: "bad_code_verifier", msg: "no" });
      return send(200, session(made.user));
    }
    case "/auth/v1/logout":
      counts.signedOut++;
      return reply.writeHead(204).end();
    default:
      return send(404);
  }
}).listen(port, "127.0.0.1");
