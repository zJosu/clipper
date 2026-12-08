"use client";

import { Ban, Check, Circle, Loader2, SkipForward, X } from "lucide-react";

import { PIPELINE_STAGE_LABELS } from "@/lib/api/constants";
import type { JobRead, PipelineStageKey, StageState, StageStatus } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { elapsedSeconds, formatElapsed, useNow } from "./use-now";

const PIPELINE_KEYS = Object.keys(PIPELINE_STAGE_LABELS) as PipelineStageKey[];

/** The job's stages, or the 8 pipeline stages as pending when the backend didn't plan any yet. */
export function stagesOf(job: JobRead | null): StageState[] {
  if (job && job.stages.length > 0) return job.stages;
  return PIPELINE_KEYS.map((key) => ({
    key,
    label: PIPELINE_STAGE_LABELS[key],
    status: "pending",
    progress: 0,
    message: "",
    started_at: null,
    finished_at: null,
    error: null,
  }));
}

function StageIcon({ status, index }: { status: StageStatus; index: number }) {
  const base = "flex size-7 shrink-0 items-center justify-center rounded-full border transition-colors duration-200";
  switch (status) {
    case "running":
      return (
        <span className={cn(base, "border-primary/50 bg-primary/12 text-primary")}>
          <Loader2 className="size-3.5 animate-spin" aria-hidden />
        </span>
      );
    case "done":
      return (
        <span className={cn(base, "border-success/30 bg-success/12 text-success")}>
          <Check className="size-3.5" aria-hidden />
        </span>
      );
    case "skipped":
      return (
        <span className={cn(base, "border-border bg-muted text-muted-foreground")}>
          <SkipForward className="size-3" aria-hidden />
        </span>
      );
    case "failed":
      return (
        <span className={cn(base, "border-destructive/40 bg-destructive/12 text-destructive")}>
          <X className="size-3.5" aria-hidden />
        </span>
      );
    case "cancelled":
      return (
        <span className={cn(base, "border-border bg-muted text-muted-foreground")}>
          <Ban className="size-3" aria-hidden />
        </span>
      );
    default:
      return (
        <span className={cn(base, "border-border bg-background text-muted-foreground")}>
          {index >= 0 ? <span className="text-[11px] font-medium tabular-nums">{index + 1}</span> : <Circle className="size-2" />}
        </span>
      );
  }
}

const STATUS_TEXT: Partial<Record<StageStatus, string>> = {
  skipped: "Skipped",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** Vertical stepper of job stages with measured progress, live message and elapsed time. */
export function StageList({
  stages,
  attention,
  notes,
}: {
  stages: StageState[];
  attention?: boolean;
  /** Static per-stage hints shown while the backend has no message for the stage (e.g. selected ranges). */
  notes?: Partial<Record<string, string>>;
}) {
  const anyRunning = stages.some((s) => s.status === "running");
  const now = useNow(anyRunning);

  return (
    <ol className="relative">
      {stages.map((stage, i) => {
        const last = i === stages.length - 1;
        const elapsed = elapsedSeconds(stage.started_at, stage.finished_at, now);
        const running = stage.status === "running";
        const failed = stage.status === "failed";
        const showProgress = running && stage.progress > 0;
        return (
          <li key={stage.key} className="relative flex gap-3.5 pb-5 last:pb-0" aria-current={running ? "step" : undefined}>
            {!last ? (
              <span
                className={cn(
                  "absolute top-8 bottom-1 left-[13.5px] w-px",
                  stage.status === "done" || stage.status === "skipped" ? "bg-success/30" : "bg-border",
                )}
                aria-hidden
              />
            ) : null}
            <StageIcon status={stage.status} index={i} />
            <div className="min-w-0 flex-1 pt-1">
              <div className="flex items-baseline justify-between gap-3">
                <p
                  className={cn(
                    "text-sm font-medium",
                    stage.status === "pending" && "text-muted-foreground",
                    (stage.status === "skipped" || stage.status === "cancelled") && "text-muted-foreground",
                    failed && (attention ? "text-warning" : "text-destructive"),
                  )}
                >
                  {stage.label}
                </p>
                <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                  {showProgress ? `${Math.floor(stage.progress * 100)}% · ` : null}
                  {STATUS_TEXT[stage.status] && !elapsed ? STATUS_TEXT[stage.status] : null}
                  {elapsed !== null && stage.status !== "pending" ? formatElapsed(elapsed) : null}
                </span>
              </div>
              {showProgress ? (
                <div
                  className="mt-2 h-1 overflow-hidden rounded-full bg-muted"
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.floor(stage.progress * 100)}
                  aria-label={`${stage.label} progress`}
                >
                  <div
                    className="h-full rounded-full bg-primary transition-[width] duration-500 ease-out"
                    style={{ width: `${Math.min(100, stage.progress * 100)}%` }}
                  />
                </div>
              ) : null}
              {failed && stage.error ? (
                <p className={cn("mt-1 text-xs break-words", attention ? "text-warning" : "text-destructive")}>
                  {stage.error.message}
                </p>
              ) : stage.message && (running || stage.status === "skipped" || stage.status === "done") ? (
                <p
                  className="mt-1 truncate text-xs text-muted-foreground"
                  title={stage.message}
                >
                  {stage.message}
                </p>
              ) : notes?.[stage.key] && !failed ? (
                <p className="mt-1 truncate text-xs text-muted-foreground" title={notes[stage.key]}>
                  {notes[stage.key]}
                </p>
              ) : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
