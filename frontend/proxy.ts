import { NextResponse, type NextRequest } from "next/server";
import { isLocalHost } from "@/lib/gateway";
import { GUEST_COOKIE, isHosted, isThisSite, readHosted } from "@/lib/hosted";
import { authClient } from "@/lib/session";

/** Runs before every page: only for the address it is meant for, and a strict
 * policy for what a page may load. Even text that got through as code could not
 * send anything to another site.
 */
export async function proxy(request: NextRequest) {
  if (isHosted(process.env)) return publicSite(request);
  if (!isLocalHost(request.headers.get("host"))) {
    return new NextResponse("This app only answers on this machine.", {
      status: 403,
    });
  }
  return protectedPage(request);
}

/** Sends visitors without a session to the welcome page and renews a sign-in
 * that is about to end. The pages hold no data: whether a session is good is
 * checked by the backend, for every request.
 */
async function publicSite(request: NextRequest) {
  const hosted = readHosted(process.env);
  if (!hosted) return new NextResponse("Praxis is not set up.", { status: 503 });
  if (!isThisSite(hosted, request.headers.get("host"))) {
    return new NextResponse("Praxis does not answer at this address.", { status: 403 });
  }
  const renewed: Parameters<NextResponse["cookies"]["set"]>[] = [];
  let known = request.cookies.has(GUEST_COOKIE);
  if (!known) {
    const { data } = await authClient(hosted, {
      getAll: () => request.cookies.getAll(),
      set: (name, value, options) => {
        request.cookies.set(name, value); // for the page or route itself
        renewed.push([name, value, options]); // for the browser
      },
    }).auth.getSession();
    known = !!data.session;
  }
  const open = /^\/(welcome$|auth\/|api\/|brand\/)/.test(request.nextUrl.pathname);
  const reply = known || open ? protectedPage(request) : NextResponse.redirect(`${hosted.origin}/welcome`, 303);
  for (const cookie of renewed) reply.cookies.set(...cookie);
  reply.headers.set("cache-control", "private, no-store");
  if (hosted.origin.startsWith("https:")) reply.headers.set("strict-transport-security", "max-age=31536000");
  return reply;
}

function protectedPage(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  const dev = process.env.NODE_ENV === "development";
  const policy = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    `connect-src 'self'${dev ? " ws://127.0.0.1:* ws://localhost:*" : ""}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
  const headers = new Headers(request.headers);
  headers.set("content-security-policy", policy); // Next reads the nonce here
  const reply = NextResponse.next({ request: { headers } });
  reply.headers.set("content-security-policy", policy);
  reply.headers.set("referrer-policy", "no-referrer");
  reply.headers.set("x-content-type-options", "nosniff");
  return reply;
}

export const config = { matcher: ["/((?!_next/static|_next/image|icon.svg).*)"] };
