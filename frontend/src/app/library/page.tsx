import type { Metadata } from "next";

import { PageContainer, PageHeader } from "@/components/common";
import { LibraryView } from "@/components/library/library-view";

export const metadata: Metadata = { title: "Clip library" };

export default function LibraryPage() {
  return (
    <PageContainer>
      <PageHeader title="Clip library" description="All clips across your projects, ready to review and export." />
      <LibraryView />
    </PageContainer>
  );
}
