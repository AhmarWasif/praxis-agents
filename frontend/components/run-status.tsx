import { Pill } from "@/components/ui";
import type { Schemas } from "@/lib/api";

type Status = Schemas["RunView"]["status"];

const TEXT: Record<Status, [string, "good" | "bad" | "design" | "act" | "", boolean?]> = {
  queued: ["Queued", "design", true],
  running: ["Running", "design", true],
  awaiting_approval: ["Approval required", "act"],
  interrupted: ["Interrupted", "bad"],
  succeeded: ["Completed", "good"],
  failed: ["Failed", "bad"],
};

export const isMoving = (status: Status) => status === "queued" || status === "running";
export const isOver = (status: Status) => status === "succeeded" || status === "failed";

export function RunStatus({ status }: { status: Status }) {
  const [text, tone, busy] = TEXT[status];
  return <Pill tone={tone} busy={busy}>{text}</Pill>;
}
