"use client";

import { ArrowRight, FolderOpen } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { CardGridSkeleton, EmptyState, ErrorState } from "@/components/common";
import { DeleteProjectDialog } from "@/components/project/delete-project-dialog";
import { ProjectCard } from "@/components/project/project-card";
import { Button } from "@/components/ui/button";
import { useProjects } from "@/lib/api/hooks";
import type { ProjectSummary } from "@/lib/api/types";

const RECENT_LIMIT = 8;

export function RecentProjects() {
  const projects = useProjects({ limit: RECENT_LIMIT });
  const [toDelete, setToDelete] = useState<ProjectSummary | null>(null);

  return (
    <section aria-labelledby="recent-projects-title" className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <h2 id="recent-projects-title" className="text-base font-semibold tracking-tight">
          Recent projects
        </h2>
        {projects.data && projects.data.length > 0 ? (
          <Button variant="ghost" size="sm" asChild>
            <Link href="/projects">
              View all
              <ArrowRight aria-hidden />
            </Link>
          </Button>
        ) : null}
      </div>

      {projects.isPending ? (
        <CardGridSkeleton count={4} />
      ) : projects.isError ? (
        <ErrorState error={projects.error} onRetry={() => void projects.refetch()} retrying={projects.isFetching} compact />
      ) : projects.data.length === 0 ? (
        <EmptyState
          icon={FolderOpen}
          title="No projects yet"
          description="Your projects will show up here once you generate clips from a video."
        />
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {projects.data.map((p) => (
            <ProjectCard key={p.id} project={p} onDelete={setToDelete} className="animate-fade-in-up" />
          ))}
        </div>
      )}

      <DeleteProjectDialog
        project={toDelete}
        open={!!toDelete}
        onOpenChange={(o) => !o && setToDelete(null)}
      />
    </section>
  );
}
