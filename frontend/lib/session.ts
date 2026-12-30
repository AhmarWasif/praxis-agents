/** Sessions of the public site. They are kept in cookies that scripts in the
 * page cannot read, and only this server reads them.
 */

import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import { passOn, passOnHosted, readSettings } from "./gateway";
import { GUEST_COOKIE, isHosted, readHosted, type Hosted, type Mode, type Visitor } from "./hosted";

interface Jar {
  getAll: () => { name: string; value: string }[];
  set: (name: string, value: string, options: object) => void;
}

export const cookieOptions = (hosted: Hosted) =>
  ({
    httpOnly: true,
    secure: hosted.origin.startsWith("https:"),
    sameSite: "lax",
    path: "/",
  }) as const;

/** For one request only. */
export function authClient(hosted: Hosted, jar: Jar) {
  return createServerClient(hosted.auth.url, hosted.auth.key, {
    cookieOptions: cookieOptions(hosted),
    cookies: {
      getAll: jar.getAll,
      setAll: (all) => {
        for (const { name, value, options } of all) {
          try {
            jar.set(name, value, { ...options, ...cookieOptions(hosted) });
          } catch {
            // A page cannot set cookies. proxy.ts has done it already.
          }
        }
      },
    },
  });
}

export async function jarOfRequest(): Promise<Jar & { delete: (name: string) => void }> {
  const jar = await cookies();
  return {
    getAll: () => jar.getAll(),
    set: (name, value, options) => void jar.set(name, value, options),
    delete: (name) => void jar.delete(name),
  };
}

export async function currentVisitor(hosted: Hosted): Promise<Visitor | null> {
  const jar = await jarOfRequest();
  const guest = jar.getAll().find(({ name }) => name === GUEST_COOKIE)?.value;
  if (guest) return { guest };
  const { data } = await authClient(hosted, jar).auth.getSession();
  return data.session && { token: data.session.access_token };
}

export async function currentMode(): Promise<Mode> {
  if (!isHosted(process.env)) return "local";
  const guest = (await cookies()).has(GUEST_COOKIE);
  return guest ? "guest" : "owner";
}

/** Ends whatever session there is, in this browser and at Supabase. */
export async function endSession(hosted: Hosted): Promise<void> {
  const jar = await jarOfRequest();
  const { error } = await authClient(hosted, jar).auth.signOut({ scope: "local" });
  if (error) console.error("sign-out at Supabase failed:", error.code ?? error.name);
  for (const { name } of jar.getAll()) {
    if (name === GUEST_COOKIE || name.startsWith("sb-")) jar.delete(name);
  }
}


/** A request to the API, passed on for whoever sent it. */
export async function answer(request: Request): Promise<Response> {
  if (!isHosted(process.env)) return passOn(request, readSettings(process.env));
  const hosted = readHosted(process.env);
  return passOnHosted(request, hosted, hosted && (await currentVisitor(hosted)));
}
