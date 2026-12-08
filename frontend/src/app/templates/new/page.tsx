import type { Metadata } from "next";

import { TemplateEditor } from "@/components/templates/template-editor";

export const metadata: Metadata = { title: "New brand template" };

export default function NewTemplatePage() {
  return <TemplateEditor />;
}
