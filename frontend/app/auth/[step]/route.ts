import { isOwner, isOwnPage, newGuest, refuse } from "@/lib/gateway";
import { GUEST_COOKIE, isHosted, isThisSite, readHosted, type Hosted } from "@/lib/hosted";
import { authClient, cookieOptions, endSession, jarOfRequest } from "@/lib/session";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

type Context = { params: Promise<{ step: string }> };

/** Coming and going. Everything here exists on the public site only. */
async function handle(request: Request, { params }: Context): Promise<Response> {
  const hosted = isHosted(process.env) ? readHosted(process.env) : null;
  if (!hosted || !isThisSite(hosted, request.headers.get("host"))) return refuse(404, "not_found");
  switch (`${request.method} ${(await params).step}`) {
    case "GET sign-in":
      return signIn(hosted);
    case "GET callback":
      return callback(hosted, new URL(request.url).searchParams.get("code"));
    case "POST demo":
      return isOwnPage(request.headers, hosted.origin) ? startDemo(hosted) : refuse(403, "not_from_this_app");
    case "POST leave":
      if (!isOwnPage(request.headers, hosted.origin)) return refuse(403, "not_from_this_app");
      await endSession(hosted);
      return Response.json({}, { headers: { "cache-control": "no-store" } });
    default:
      return refuse(404, "not_found");
  }
}

const go = (location: string) =>
  new Response(null, { status: 303, headers: { location, "cache-control": "no-store" } });
const welcome = (hosted: Hosted, problem: string) => go(`${hosted.origin}/welcome?problem=${problem}`);

/** To GitHub, by way of Supabase. The browser keeps a secret that the reply
 * must match, so nobody else's reply can be used here.
 */
async function signIn(hosted: Hosted) {
  const { data, error } = await authClient(hosted, await jarOfRequest()).auth.signInWithOAuth({
    provider: "github",
    options: { redirectTo: `${hosted.origin}/auth/callback`, skipBrowserRedirect: true },
  });
  return error || !data.url ? welcome(hosted, "sign_in_failed") : go(data.url);
}

async function callback(hosted: Hosted, code: string | null) {
  if (!code) return welcome(hosted, "sign_in_failed");
  const jar = await jarOfRequest();
  const { data, error } = await authClient(hosted, jar).auth.exchangeCodeForSession(code);
  if (error || !data.session) return welcome(hosted, "sign_in_failed");
  // Without an answer they may go on: the API checks every request anyway.
  if ((await isOwner(hosted, data.session.access_token)) === false) {
    await endSession(hosted);
    return welcome(hosted, "not_the_owner");
  }
  jar.delete(GUEST_COOKIE);
  return go(`${hosted.origin}/`);
}

async function startDemo(hosted: Hosted) {
  const session = await newGuest(hosted);
  if (typeof session !== "string") return session;
  // Until the browser closes; the demo is cleared every day in any case.
  (await jarOfRequest()).set(GUEST_COOKIE, session, cookieOptions(hosted));
  return Response.json({}, { status: 201, headers: { "cache-control": "no-store" } });
}

export { handle as GET, handle as POST };
