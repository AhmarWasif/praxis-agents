import { answer } from "@/lib/session";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

/** Whether the program behind this app gives scripted replies. Only the
 * scripted backend has this route. The real API has not, which is an answer.
 */
export async function GET(request: Request) {
  const reply = await answer(request);
  return reply.status === 404
    ? Response.json({ scripted: false }, { headers: { "cache-control": "no-store" } })
    : reply;
}
