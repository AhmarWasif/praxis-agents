/** Settings of the public site, which has two backends that share nothing: the
 * owner's, and the demo for guests. Read on the server only.
 */

export interface Backend {
  url: string;
  key: string;
}

export interface Hosted {
  origin: string;
  owner: Backend;
  demo: Backend;
  auth: Backend;
}

/** Who asks. Whether a session or token is good is for the backend to say. */
export type Visitor = { guest: string } | { token: string };
export type Mode = "local" | "guest" | "owner";

export const GUEST_COOKIE = "praxis_guest";
type Env = Record<string, string | undefined>;

export const isHosted = (env: Env) => env.PRAXIS_HOSTED === "1";

/** Encrypted, or on this machine for the tests. Never a path or a login in it. */
const ADDRESS = /^(https:\/\/[a-z0-9]([a-z0-9.-]*[a-z0-9])?|http:\/\/127\.0\.0\.1:\d{1,5})$/;

/** Null if anything is missing or looks wrong: then nothing is served. */
export function readHosted(env: Env): Hosted | null {
  const hosted: Hosted = {
    origin: env.PRAXIS_ORIGIN ?? "",
    owner: { url: env.PRAXIS_API_URL ?? "", key: env.PRAXIS_API_KEY ?? "" },
    demo: { url: env.PRAXIS_DEMO_URL ?? "", key: env.PRAXIS_DEMO_KEY ?? "" },
    auth: { url: env.SUPABASE_URL ?? "", key: env.SUPABASE_PUBLISHABLE_KEY ?? "" },
  };
  const { origin, owner, demo, auth } = hosted;
  const addresses = [origin, owner.url, demo.url, auth.url];
  if (!addresses.every((address) => ADDRESS.test(address))) return null;
  if (new Set(addresses).size < addresses.length) return null;
  if (owner.key.length < 32 || demo.key.length < 32 || owner.key === demo.key) return null;
  // A secret key of Supabase would open the whole database. It has no use here.
  if (!auth.key.startsWith("sb_publishable_")) return null;
  return hosted;
}

export const isThisSite = (hosted: Hosted, host: string | null) =>
  host === new URL(hosted.origin).host;
