"use client";

import { FolderOpen, LayoutGrid, List, Plus, Search, SearchX, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { CardGridSkeleton, EmptyState, ErrorState, ListSkeleton, StatusBadge } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useProjects } from "@/lib/api/hooks";
import type { ProjectStatus, ProjectSummary } from "@/lib/api/types";
import { formatDateTime, formatDuration, relativeTime } from "@/lib/format";
import { NEW_PROJECT_HREF } from "@/lib/new-project";
import { cn } from "@/lib/utils";

import { DeleteProjectDialog } from "./delete-project-dialog";
import { ProjectCard } from "./project-card";
import { Thumbnail } from "./thumbnail";
import { useDebouncedValue } from "./use-debounced-value";

type StatusFilter = "all" | "active" | ProjectStatus;

const STATUS_FILTERS: ReadonlyArray<{ value: StatusFilter; label: string }> = [
  { value: "all", label: "All statuses" },
  { value: "active", label: "In progress" },
  { value: "ready", label: "Ready" },
  { value: "failed", label: "Failed" },
  { value: "interrupted", label: "Interrupted" },
  { value: "cancelled", label: "Cancelled" },
];

const ACTIVE: readonly ProjectStatus[] = ["draft", "queued", "processing"];
const PAGE_LIMIT = 200;

function matchesStatus(p: ProjectSummary, filter: StatusFilter): boolean {
  if (filter === "all") return true;
  if (filter === "active") return ACTIVE.includes(p.status);
  return p.status === filter;
}

/** /projects — searchable grid/list of projects with status filter and delete. */
export function ProjectsBrowser() {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const [status, setStatus] = useState<StatusFilter>("all");
  const [view, setView] = useState<"grid" | "list">("grid");
  const [toDelete, setToDelete] = useState<ProjectSummary | null>(null);

  const projects = useProjects({ limit: PAGE_LIMIT, q: q || undefined });
  const filtered = useMemo(
    () => (projects.data ?? []).filter((p) => matchesStatus(p, status)),
    [projects.data, status],
  );
  const filtering = !!q || status !== "all";

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <div className="relative flex-1 sm:max-w-sm">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search title, author or URL"
            aria-label="Search projects"
            className="pl-8"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery("")}
              aria-label="Clear search"
              className="absolute top-1/2 right-1.5 flex size-5 -translate-y-1/2 items-center justify-center rounded text-muted-foreground transition-colors hover:text-foreground"
            >
              <X className="size-3.5" />
            </button>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <Select value={status} onValueChange={(v) => setStatus(v as StatusFilter)}>
            <SelectTrigger className="w-40" aria-label="Filter by status">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {STATUS_FILTERS.map((f) => (
                <SelectItem key={f.value} value={f.value}>
                  {f.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="ml-auto flex rounded-lg border border-border p-0.5 sm:ml-0" role="radiogroup" aria-label="View">
            {(["grid", "list"] as const).map((v) => {
              const Icon = v === "grid" ? LayoutGrid : List;
              return (
                <button
                  key={v}
                  type="button"
                  role="radio"
                  aria-checked={view === v}
                  aria-label={v === "grid" ? "Grid view" : "List view"}
                  onClick={() => setView(v)}
                  className={cn(
                    "flex size-7 items-center justify-center rounded-md transition-colors duration-150 outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                    view === v ? "bg-surface-2 text-foreground" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <Icon className="size-4" aria-hidden />
                </button>
              );
            })}
          </div>
        </div>
        {projects.data ? (
          <p className="text-xs text-muted-foreground tabular-nums sm:ml-auto">
            {filtered.length} project{filtered.length === 1 ? "" : "s"}
          </p>
        ) : null}
      </div>

      {projects.isPending ? (
        view === "grid" ? (
          <CardGridSkeleton count={8} />
        ) : (
          <ListSkeleton rows={6} />
        )
      ) : projects.isError ? (
        <ErrorState error={projects.error} onRetry={() => void projects.refetch()} retrying={projects.isFetching} />
      ) : filtered.length === 0 ? (
        filtering ? (
          <EmptyState icon={SearchX} title="No matching projects" description="Try a different search or status filter.">
            <Button
              variant="outline"
              onClick={() => {
                setQuery("");
                setStatus("all");
              }}
            >
              Clear filters
            </Button>
          </EmptyState>
        ) : (
          <EmptyState
            icon={FolderOpen}
            title="No projects yet"
            description="Create a project from a YouTube link or a local video to start generating clips."
          >
            <Button asChild>
              <Link href={NEW_PROJECT_HREF}>
                <Plus aria-hidden />
                New project
              </Link>
            </Button>
          </EmptyState>
        )
      ) : view === "grid" ? (
        <div
          className={cn(
            "grid grid-cols-1 gap-4 transition-opacity duration-150 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4",
            projects.isPlaceholderData && "opacity-60",
          )}
        >
          {filtered.map((p) => (
            <ProjectCard key={p.id} project={p} onDelete={setToDelete} />
          ))}
        </div>
      ) : (
        <ul
          className={cn(
            "divide-y divide-border overflow-hidden rounded-xl border border-border bg-card transition-opacity duration-150",
            projects.isPlaceholderData && "opacity-60",
          )}
        >
          {filtered.map((p) => (
            <li key={p.id} className="group relative flex items-center gap-3 px-3 py-2.5 transition-colors hover:bg-surface-2/50">
              <Thumbnail src={p.thumbnail_url} alt="" className="aspect-video w-24 shrink-0 rounded-md border border-border" />
              <div className="min-w-0 flex-1">
                <Link
                  href={`/projects/${p.id}`}
                  className="block truncate text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] focus-visible:underline"
                >
                  {p.title}
                </Link>
                <p className="truncate text-xs text-muted-foreground">
                  {[p.author, formatDuration(p.duration), `${p.clip_count} clip${p.clip_count === 1 ? "" : "s"}`]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <StatusBadge status={p.status} className="hidden sm:inline-flex" />
              <time
                dateTime={p.updated_at}
                title={formatDateTime(p.updated_at)}
                className="hidden w-24 text-right text-xs text-muted-foreground tabular-nums md:block"
              >
                {relativeTime(p.updated_at)}
              </time>
              <Button
                variant="ghost"
                size="icon-sm"
                className="relative z-10 text-muted-foreground hover:text-destructive"
                aria-label={`Delete ${p.title}`}
                onClick={() => setToDelete(p)}
              >
                <Trash2 />
              </Button>
            </li>
          ))}
        </ul>
      )}

      {projects.data && projects.data.length >= PAGE_LIMIT ? (
        <p className="text-center text-xs text-muted-foreground">
          Showing the {PAGE_LIMIT} most recent projects. Refine your search to find older ones.
        </p>
      ) : null}

      <DeleteProjectDialog project={toDelete} open={!!toDelete} onOpenChange={(o) => !o && setToDelete(null)} />
    </div>
  );
}
