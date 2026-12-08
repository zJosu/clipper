"use client";

import { ArrowUpRight, Download, Film, ListChecks, MessageSquareText, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { EmptyState, ErrorState, StatusBadge, TableSkeleton } from "@/components/common";
import {
  CancelJobButton,
  canCancel,
  canContinue,
  canRetry,
  ContinueJobButton,
  RetryJobButton,
} from "@/components/processing/job-actions";
import { elapsedSeconds, formatElapsed, useNow } from "@/components/processing/use-now";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { JOB_KIND_LABELS } from "@/lib/api/constants";
import { useJobs, useProjects } from "@/lib/api/hooks";
import type { JobKind, JobRead, JobStatus } from "@/lib/api/types";
import { formatDateTime, relativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

type Filter = "all" | "active" | "attention" | "finished";

const FILTERS: Record<Filter, { label: string; statuses: readonly JobStatus[] | null }> = {
  all: { label: "All", statuses: null },
  active: { label: "Active", statuses: ["queued", "running"] },
  attention: { label: "Needs attention", statuses: ["needs_attention", "failed", "interrupted"] },
  finished: { label: "Finished", statuses: ["succeeded", "cancelled"] },
};

const STATUS_ORDER: Partial<Record<JobStatus, number>> = { running: 0, needs_attention: 1, queued: 2 };

const KIND_ICONS: Record<JobKind, typeof Film> = {
  pipeline: Film,
  reanalyze: RefreshCw,
  preview: RefreshCw,
  export: Download,
  publish_texts: MessageSquareText,
};

function currentStage(job: JobRead) {
  return (
    job.stages.find((s) => s.status === "running") ??
    job.stages.find((s) => s.status === "failed") ??
    (job.current_stage ? job.stages.find((s) => s.key === job.current_stage) : undefined)
  );
}

function JobProgress({ job }: { job: JobRead }) {
  const pct = Math.floor(Math.min(1, Math.max(0, job.progress)) * 100);
  if (job.status === "queued") return <span className="text-xs text-muted-foreground">Waiting</span>;
  if (job.status === "succeeded") return <span className="text-xs text-muted-foreground tabular-nums">100%</span>;
  if (pct === 0 && job.status !== "running") return <span className="text-xs text-muted-foreground">—</span>;
  return (
    <div className="flex items-center gap-2">
      <div
        className="h-1.5 w-20 overflow-hidden rounded-full bg-muted"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-label={`${job.title} progress`}
      >
        <div
          className={cn(
            "h-full rounded-full transition-[width] duration-500",
            job.status === "failed" ? "bg-destructive" : job.status === "needs_attention" ? "bg-warning" : "bg-primary",
          )}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="w-8 text-xs text-muted-foreground tabular-nums">{pct}%</span>
    </div>
  );
}

/** /queue — all jobs with live progress (WebSocket) and cancel / retry / continue actions. */
export function QueueView() {
  const [filter, setFilter] = useState<Filter>("all");
  const jobs = useJobs({ limit: 200 });
  const projects = useProjects({ limit: 500 });
  const titles = useMemo(() => new Map((projects.data ?? []).map((p) => [p.id, p.title])), [projects.data]);

  const all = useMemo(() => jobs.data ?? [], [jobs.data]);
  const anyRunning = all.some((j) => j.status === "running");
  const now = useNow(anyRunning);

  const counts = useMemo(() => {
    const c: Record<Filter, number> = { all: all.length, active: 0, attention: 0, finished: 0 };
    for (const j of all) {
      for (const f of ["active", "attention", "finished"] as const) {
        if (FILTERS[f].statuses?.includes(j.status)) c[f]++;
      }
    }
    return c;
  }, [all]);

  const rows = useMemo(() => {
    const statuses = FILTERS[filter].statuses;
    return all
      .filter((j) => !statuses || statuses.includes(j.status))
      .sort((a, b) => {
        const oa = STATUS_ORDER[a.status] ?? 9;
        const ob = STATUS_ORDER[b.status] ?? 9;
        if (oa !== ob) return oa - ob;
        return Date.parse(b.created_at) - Date.parse(a.created_at);
      });
  }, [all, filter]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-1 rounded-lg border border-border bg-surface-2/30 p-1 sm:w-fit" role="tablist" aria-label="Filter jobs">
        {(Object.keys(FILTERS) as Filter[]).map((f) => (
          <button
            key={f}
            type="button"
            role="tab"
            aria-selected={filter === f}
            onClick={() => setFilter(f)}
            className={cn(
              "flex h-7 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors duration-150 outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
              filter === f ? "bg-surface-2 text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {FILTERS[f].label}
            <span
              className={cn(
                "rounded-full px-1.5 text-[10.5px] tabular-nums",
                f === "attention" && counts.attention > 0 ? "bg-warning/15 text-warning" : "bg-muted text-muted-foreground",
              )}
            >
              {counts[f]}
            </span>
          </button>
        ))}
      </div>

      {jobs.isPending ? (
        <TableSkeleton rows={6} cols={5} />
      ) : jobs.isError ? (
        <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} retrying={jobs.isFetching} />
      ) : rows.length === 0 ? (
        <EmptyState
          icon={ListChecks}
          title={filter === "all" ? "No jobs yet" : `No ${FILTERS[filter].label.toLowerCase()} jobs`}
          description={
            filter === "all"
              ? "Clip generation, previews and exports will be listed here while they run."
              : "Jobs matching this filter will show up here."
          }
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-4">Job</TableHead>
                <TableHead className="hidden md:table-cell">Project</TableHead>
                <TableHead className="hidden sm:table-cell">Status</TableHead>
                <TableHead className="hidden lg:table-cell">Current stage</TableHead>
                <TableHead className="hidden sm:table-cell">Progress</TableHead>
                <TableHead className="hidden xl:table-cell">Created</TableHead>
                <TableHead className="hidden sm:table-cell">Duration</TableHead>
                <TableHead className="pr-4 text-right">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((job) => {
                const Icon = KIND_ICONS[job.kind] ?? Film;
                const stage = currentStage(job);
                const elapsed = elapsedSeconds(job.started_at, job.finished_at, now);
                const projectTitle = job.project_id ? titles.get(job.project_id) : null;
                return (
                  <TableRow key={job.id} className="animate-fade-in">
                    <TableCell className="max-w-[calc(100vw-10rem)] pl-4 sm:max-w-64">
                      <div className="flex items-center gap-2.5">
                        <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-border bg-surface-2 text-muted-foreground">
                          <Icon className="size-3.5" aria-hidden />
                        </span>
                        <div className="min-w-0">
                          <p className="text-sm font-medium leading-snug break-words whitespace-normal" title={job.title}>
                            {job.title}
                          </p>
                          <div className="mt-1 flex flex-wrap items-center gap-1.5">
                            <p className="text-[11px] text-muted-foreground">{JOB_KIND_LABELS[job.kind]}</p>
                            {/* phones: the status column is hidden, keep the status next to the job */}
                            <StatusBadge status={job.status} className="sm:hidden" />
                          </div>
                        </div>
                      </div>
                    </TableCell>
                    <TableCell className="hidden max-w-48 md:table-cell">
                      {job.project_id ? (
                        <Link
                          href={`/projects/${job.project_id}`}
                          className="block text-sm break-words whitespace-normal text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
                        >
                          {projectTitle ?? "Open project"}
                        </Link>
                      ) : (
                        <span className="text-sm text-muted-foreground">Several projects</span>
                      )}
                    </TableCell>
                    <TableCell className="hidden sm:table-cell">
                      <StatusBadge status={job.status} />
                    </TableCell>
                    <TableCell className="hidden max-w-60 lg:table-cell">
                      {stage ? (
                        <div className="min-w-0">
                          <p className="truncate text-sm">{stage.label}</p>
                          {job.status === "running" && (stage.message || job.message) ? (
                            <p className="truncate text-[11px] text-muted-foreground" title={stage.message || job.message}>
                              {stage.message || job.message}
                            </p>
                          ) : job.error && job.status !== "succeeded" ? (
                            <p className="truncate text-[11px] text-destructive" title={job.error.message}>
                              {job.error.message}
                            </p>
                          ) : null}
                        </div>
                      ) : (
                        <span className="text-sm text-muted-foreground">—</span>
                      )}
                    </TableCell>
                    <TableCell className="hidden sm:table-cell">
                      <JobProgress job={job} />
                    </TableCell>
                    <TableCell className="hidden text-xs text-muted-foreground xl:table-cell">
                      <time dateTime={job.created_at} title={formatDateTime(job.created_at)}>
                        {relativeTime(job.created_at)}
                      </time>
                    </TableCell>
                    <TableCell className="hidden font-mono text-xs text-muted-foreground tabular-nums sm:table-cell">
                      {elapsed !== null ? formatElapsed(elapsed) : "—"}
                    </TableCell>
                    <TableCell className="pr-4">
                      <div className="flex items-center justify-end gap-1">
                        {canContinue(job) ? <ContinueJobButton job={job} size="xs" variant="ghost" label="Continue" /> : null}
                        {canRetry(job) ? <RetryJobButton job={job} size="xs" variant="ghost" /> : null}
                        {canCancel(job) ? <CancelJobButton job={job} size="xs" variant="ghost" /> : null}
                        {job.project_id ? (
                          <Button variant="ghost" size="icon-xs" asChild>
                            <Link href={`/projects/${job.project_id}`} aria-label="Open project">
                              <ArrowUpRight />
                            </Link>
                          </Button>
                        ) : null}
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
