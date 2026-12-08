"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";

import { DetailSkeleton, ErrorState, PageHeaderSkeleton } from "@/components/common";
import { ProcessingView } from "@/components/processing/processing-view";
import { ResultsView } from "@/components/results/results-view";
import { Button } from "@/components/ui/button";
import { isApiError } from "@/lib/api/client";
import { useProject } from "@/lib/api/hooks";

import { projectMode } from "./project-mode";

/** /projects/[id] — switches between processing and results as the job advances (live via WebSocket). */
export function ProjectView({ id }: { id: string }) {
  const project = useProject(id);

  if (project.isPending) {
    return (
      <div>
        <PageHeaderSkeleton />
        <DetailSkeleton />
      </div>
    );
  }
  if (project.isError) {
    const notFound = isApiError(project.error) && project.error.isNotFound;
    return (
      <ErrorState
        error={project.error}
        title={notFound ? "Project not found" : undefined}
        onRetry={notFound ? undefined : () => void project.refetch()}
        retrying={project.isFetching}
      >
        <Button variant="ghost" asChild>
          <Link href="/projects">
            <ArrowLeft aria-hidden />
            My projects
          </Link>
        </Button>
      </ErrorState>
    );
  }

  const p = project.data;
  return projectMode(p) === "processing" ? (
    <ProcessingView project={p} job={p.last_job} />
  ) : (
    <ResultsView project={p} job={p.last_job} />
  );
}
