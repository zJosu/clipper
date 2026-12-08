import { Plus } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { PageContainer, PageHeader } from "@/components/common";
import { ProjectsBrowser } from "@/components/project/projects-browser";
import { Button } from "@/components/ui/button";

export const metadata: Metadata = { title: "My projects" };

export default function ProjectsPage() {
  return (
    <PageContainer>
      <PageHeader
        title="My projects"
        description="Every video you have imported and its generated clips."
        actions={
          <Button asChild>
            <Link href="/#new">
              <Plus aria-hidden />
              New project
            </Link>
          </Button>
        }
      />
      <ProjectsBrowser />
    </PageContainer>
  );
}
