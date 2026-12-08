import type { Metadata } from "next";

import { PageContainer, PageHeader } from "@/components/common";
import { QueueView } from "@/components/queue/queue-view";

export const metadata: Metadata = { title: "Processing queue" };

export default function QueuePage() {
  return (
    <PageContainer>
      <PageHeader title="Processing queue" description="Imports, analyses, previews and exports running on this Mac." />
      <QueueView />
    </PageContainer>
  );
}
