import type { Metadata } from "next";

import { TemplateEditorLoader } from "@/components/templates/template-editor-loader";

export const metadata: Metadata = { title: "Brand template" };

export default async function TemplatePage({ params }: PageProps<"/templates/[id]">) {
  const { id } = await params;
  return <TemplateEditorLoader id={id} />;
}
