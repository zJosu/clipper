import type { Metadata } from "next";

import { PageContainer } from "@/components/common";
import { ProjectView } from "@/components/project/project-view";

export const metadata: Metadata = { title: "Project" };

export default async function ProjectPage({ params }: PageProps<"/projects/[id]">) {
  const { id } = await params;
  return (
    <PageContainer>
      <ProjectView id={id} />
    </PageContainer>
  );
}
