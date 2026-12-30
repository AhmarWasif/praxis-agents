import { redirect } from "next/navigation";

export default async function Project({ params }: { params: Promise<{ projectId: string }> }) {
  redirect(`/projects/${(await params).projectId}/discovery`);
}
