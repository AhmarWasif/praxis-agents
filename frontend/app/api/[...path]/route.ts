import { answer } from "@/lib/session";

export const dynamic = "force-dynamic";
export const maxDuration = 60; // seconds, on Vercel; enough to wake a backend

export { answer as GET, answer as POST, answer as PUT };
