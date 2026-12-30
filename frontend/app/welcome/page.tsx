import { redirect } from "next/navigation";
import { EnterDemo } from "@/components/enter-demo";
import { Logo } from "@/components/logo";
import { Note } from "@/components/ui";
import { isHosted } from "@/lib/hosted";

const PROBLEMS: Record<string, string> = {
  session_ended: "Your session has ended. The demo is cleared every day at 04:00 UTC.",
  sign_in_failed: "The sign-in did not work. Nothing was changed; you can try again.",
  not_the_owner: "This account does not own this Praxis. The demo is open to everyone.",
};

export default async function Welcome({ searchParams }: { searchParams: Promise<{ problem?: string | string[] }> }) {
  if (!isHosted(process.env)) redirect("/");
  const { problem } = await searchParams;
  const text = typeof problem === "string" && Object.hasOwn(PROBLEMS, problem) ? PROBLEMS[problem] : null;
  return (
    <main className="welcome">
      <Logo height={32} />
      {text && <Note tone="warn">{text}</Note>}
      <section className="hero">
        <div className="hero-text">
          <h1>Turn process documents into governed agent workflows</h1>
          <p>Praxis extracts the rules, designs the agent team, and stops for your approval before anything is changed.</p>
        </div>
        <EnterDemo />
      </section>
      <footer>
        <span>The demo calls no AI model, writes to no real system, and is cleared every day.</span>
        {/* Not a Next link: it leaves the site. */}
        {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
        <a href="/auth/sign-in">Owner sign-in with GitHub</a>
      </footer>
    </main>
  );
}
