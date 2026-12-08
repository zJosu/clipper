"use client";

import { Clapperboard, Loader2, Plus, Search, SearchX, X } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { CardGridSkeleton, EmptyState, ErrorState, statusLabel } from "@/components/common";
import { useDebouncedValue } from "@/components/project/use-debounced-value";
import { ClipGrid, dominantAspect } from "@/components/results/clip-grid";
import { BatchActionBar, SelectAllCheckbox, useClipSelection } from "@/components/results/clip-selection";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CLIP_SORT_LABELS, CLIP_STATUSES } from "@/lib/api/constants";
import { useLibraryClips, useProjects, useProjectsSourceRanges } from "@/lib/api/hooks";
import type { ClipSort, ClipStatus, LibraryClipParams } from "@/lib/api/types";
import { NEW_PROJECT_HREF } from "@/lib/new-project";

const LIBRARY_SORTS: readonly ClipSort[] = ["created", "score", "relevance", "duration"];
const PAGE_SIZE = 48;
const ALL = "__all__";
const MIN_SCORES = [
  { value: ALL, label: "Any score" },
  { value: "40", label: "Score 40+" },
  { value: "60", label: "Score 60+" },
  { value: "80", label: "Score 80+" },
] as const;

/** /library — every clip across projects, server-side search/sort/filters, batch actions. */
export function LibraryView() {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 300);
  const [sort, setSort] = useState<ClipSort>("created");
  const [status, setStatus] = useState<ClipStatus | typeof ALL>(ALL);
  const [projectId, setProjectId] = useState<string>(ALL);
  const [minScore, setMinScore] = useState<string>(ALL);
  const [limit, setLimit] = useState(PAGE_SIZE);

  const params: LibraryClipParams = {
    sort,
    q: q || undefined,
    status: status === ALL ? undefined : status,
    project_id: projectId === ALL ? undefined : projectId,
    min_score: minScore === ALL ? undefined : Number(minScore),
    limit,
  };
  const clips = useLibraryClips(params);
  const projectIds = useMemo(() => (clips.data?.items ?? []).map((c) => c.project_id), [clips.data]);
  const rangesByProject = useProjectsSourceRanges(projectIds);
  const projects = useProjects({ limit: 200 });

  const items = useMemo(() => clips.data?.items ?? [], [clips.data]);
  const total = clips.data?.total ?? 0;
  const selection = useClipSelection(items);
  const filtering = !!q || status !== ALL || projectId !== ALL || minScore !== ALL;

  const resetPaging = () => setLimit(PAGE_SIZE);
  const clearFilters = () => {
    setQuery("");
    setStatus(ALL);
    setProjectId(ALL);
    setMinScore(ALL);
    resetPaging();
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-2 lg:flex-row lg:items-center">
        <div className="relative flex-1 lg:max-w-xs">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              resetPaging();
            }}
            placeholder="Search titles, transcripts, projects"
            aria-label="Search clips"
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
        <div className="flex flex-wrap items-center gap-2">
          <SelectAllCheckbox selection={selection} total={items.length} />
          <Select
            value={sort}
            onValueChange={(v) => {
              setSort(v as ClipSort);
              resetPaging();
            }}
          >
            <SelectTrigger className="w-48" aria-label="Sort clips">
              <span className="text-muted-foreground">Sort:</span>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {LIBRARY_SORTS.map((s) => (
                <SelectItem key={s} value={s}>
                  {CLIP_SORT_LABELS[s]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={status}
            onValueChange={(v) => {
              setStatus(v as ClipStatus | typeof ALL);
              resetPaging();
            }}
          >
            <SelectTrigger className="w-36" aria-label="Filter by status">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All statuses</SelectItem>
              {CLIP_STATUSES.map((s) => (
                <SelectItem key={s} value={s}>
                  {statusLabel(s)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={projectId}
            onValueChange={(v) => {
              setProjectId(v);
              resetPaging();
            }}
          >
            <SelectTrigger className="w-48" aria-label="Filter by project">
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="max-h-72">
              <SelectItem value={ALL}>All projects</SelectItem>
              {(projects.data ?? []).map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  <span className="max-w-60 truncate">{p.title}</span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={minScore}
            onValueChange={(v) => {
              setMinScore(v);
              resetPaging();
            }}
          >
            <SelectTrigger className="w-32" aria-label="Minimum score">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {MIN_SCORES.map((m) => (
                <SelectItem key={m.value} value={m.value}>
                  {m.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {clips.data ? (
          <p className="text-xs text-muted-foreground tabular-nums lg:ml-auto">
            {total} clip{total === 1 ? "" : "s"}
          </p>
        ) : null}
      </div>

      {clips.isPending ? (
        <CardGridSkeleton count={10} aspect="vertical" />
      ) : clips.isError ? (
        <ErrorState error={clips.error} onRetry={() => void clips.refetch()} retrying={clips.isFetching} />
      ) : items.length === 0 ? (
        filtering ? (
          <EmptyState icon={SearchX} title="No clips match" description="Try another search or clear the filters.">
            <Button variant="outline" onClick={clearFilters}>
              Clear filters
            </Button>
          </EmptyState>
        ) : (
          <EmptyState
            icon={Clapperboard}
            title="Your library is empty"
            description="Clips from all your projects appear here once they're generated."
          >
            <Button asChild>
              <Link href={NEW_PROJECT_HREF}>
                <Plus aria-hidden />
                New project
              </Link>
            </Button>
          </EmptyState>
        )
      ) : (
        <>
          <ClipGrid
            clips={items}
            selection={selection}
            showProject
            aspect={dominantAspect(items)}
            dimmed={clips.isPlaceholderData}
            rangesFor={(id) => rangesByProject.get(id)}
          />
          {items.length < total ? (
            <div className="flex justify-center pt-2">
              <Button variant="outline" onClick={() => setLimit((l) => l + PAGE_SIZE)} disabled={clips.isFetching}>
                {clips.isFetching ? <Loader2 className="animate-spin" aria-hidden /> : null}
                Load more ({total - items.length} remaining)
              </Button>
            </div>
          ) : null}
        </>
      )}
      <BatchActionBar selection={selection} />
    </div>
  );
}
