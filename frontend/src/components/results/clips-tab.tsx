"use client";

import { Clapperboard, FilterX, Loader2, MessageSquareText, Scissors, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { useMemo, useState } from "react";

import { CardGridSkeleton, EmptyState, ErrorState, statusLabel } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CLIP_SORT_LABELS, CLIP_STATUSES } from "@/lib/api/constants";
import { isJobActive } from "@/lib/api/constants";
import { useGenerateProjectPublishTexts, useJobs, useProjectClips } from "@/lib/api/hooks";
import type { ClipSort, ClipStatus, ProjectRead } from "@/lib/api/types";

import { categoryLabel } from "./clip-card";
import { ClipGrid } from "./clip-grid";
import { BatchActionBar, SelectAllCheckbox, useClipSelection } from "./clip-selection";

const PROJECT_SORTS: readonly ClipSort[] = ["relevance", "score", "duration", "chronological"];
const ALL = "__all__";

export function ClipsTab({ project, onGoToSource }: { project: ProjectRead; onGoToSource: () => void }) {
  const [sort, setSort] = useState<ClipSort>("relevance");
  const [category, setCategory] = useState<string>(ALL);
  const [status, setStatus] = useState<ClipStatus | typeof ALL>(ALL);
  const clips = useProjectClips(project.id, sort);

  const all = useMemo(() => clips.data ?? [], [clips.data]);
  const categories = useMemo(
    () => Array.from(new Set(all.map((c) => c.category).filter(Boolean))).sort(),
    [all],
  );
  const visible = useMemo(
    () => all.filter((c) => (category === ALL || c.category === category) && (status === ALL || c.status === status)),
    [all, category, status],
  );
  const selection = useClipSelection(visible);
  const publishJobs = useJobs({ project_id: project.id, kind: "publish_texts", limit: 5 });
  const publishRunning = (publishJobs.data ?? []).some((j) => isJobActive(j.status));
  const genAll = useGenerateProjectPublishTexts();
  const generateAll = () =>
    genAll.mutate(
      { id: project.id },
      {
        onSuccess: () =>
          toast.success("Generating publish texts for every clip", {
            description: "Runs in the background with the local LLM; follow it in the processing queue.",
          }),
      },
    );

  if (clips.isPending) return <CardGridSkeleton count={10} aspect="vertical" />;
  if (clips.isError) return <ErrorState error={clips.error} onRetry={() => void clips.refetch()} retrying={clips.isFetching} />;

  if (all.length === 0) {
    return (
      <EmptyState
        icon={Clapperboard}
        title="No clips were found"
        description="Nothing passed the minimum score with the current settings. Re-analyze with different instructions or a lower minimum relevance, or cut clips manually from the source."
      >
        <Button variant="outline" onClick={onGoToSource}>
          <Scissors aria-hidden />
          Extract manually
        </Button>
      </EmptyState>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <SelectAllCheckbox selection={selection} total={visible.length} />
        <Select value={sort} onValueChange={(v) => setSort(v as ClipSort)}>
          <SelectTrigger className="w-44" aria-label="Sort clips">
            <span className="text-muted-foreground">Sort:</span>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PROJECT_SORTS.map((s) => (
              <SelectItem key={s} value={s}>
                {CLIP_SORT_LABELS[s]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {categories.length > 1 ? (
          <Select value={category} onValueChange={setCategory}>
            <SelectTrigger className="w-44" aria-label="Filter by category">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All categories</SelectItem>
              {categories.map((c) => (
                <SelectItem key={c} value={c}>
                  {categoryLabel(c)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : null}
        <Select value={status} onValueChange={(v) => setStatus(v as ClipStatus | typeof ALL)}>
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
        <Button variant="outline" size="sm" onClick={generateAll} disabled={genAll.isPending || publishRunning}>
          {genAll.isPending || publishRunning ? <Loader2 className="animate-spin" aria-hidden /> : <MessageSquareText aria-hidden />}
          {publishRunning ? "Writing publish texts…" : "Publish texts for all"}
        </Button>
        <p className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground tabular-nums">
          {project.selection_mode === "signals_only" ? null : <Sparkles className="size-3 text-primary" aria-hidden />}
          {visible.length === all.length ? `${all.length} clips` : `${visible.length} of ${all.length} clips`}
        </p>
      </div>

      {visible.length === 0 ? (
        <EmptyState icon={FilterX} title="No clips match these filters">
          <Button
            variant="outline"
            onClick={() => {
              setCategory(ALL);
              setStatus(ALL);
            }}
          >
            Clear filters
          </Button>
        </EmptyState>
      ) : (
        <ClipGrid
          clips={visible}
          selection={selection}
          aspect={project.settings.aspect_ratio}
          dimmed={clips.isPlaceholderData}
          rangesFor={() => project.source_ranges}
        />
      )}
      <BatchActionBar selection={selection} />
    </div>
  );
}
