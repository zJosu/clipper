import type { Metadata } from "next";

import { ClipEditor } from "@/components/editor/clip-editor";

export const metadata: Metadata = { title: "Clip editor" };

export default async function ClipEditorPage({ params }: PageProps<"/projects/[id]/clips/[clipId]">) {
  const { id, clipId } = await params;
  return <ClipEditor projectId={id} clipId={clipId} />;
}
