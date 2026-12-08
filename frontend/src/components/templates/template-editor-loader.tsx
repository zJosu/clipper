"use client";

import { DetailSkeleton, ErrorState, PageContainer } from "@/components/common";
import { useTemplate } from "@/lib/api/hooks";

import { TemplateEditor } from "./template-editor";

/** Loads a template, then mounts the editor keyed by id (fresh draft per template). */
export function TemplateEditorLoader({ id }: { id: string }) {
  const q = useTemplate(id, { staleTime: 0 });
  if (q.isLoading) {
    return (
      <PageContainer className="max-w-6xl">
        <DetailSkeleton />
      </PageContainer>
    );
  }
  if (q.isError || !q.data) {
    return (
      <PageContainer className="max-w-6xl">
        <ErrorState error={q.error} title="Template not available" onRetry={() => void q.refetch()} />
      </PageContainer>
    );
  }
  return <TemplateEditor key={q.data.id} initial={q.data} />;
}
