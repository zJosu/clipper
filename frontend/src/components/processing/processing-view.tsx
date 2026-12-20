"use client";

import { AlertTriangle, BrainCircuit, Clock, ExternalLink, Info, ListChecks, XCircle } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { PageHeader, StatusBadge } from "@/components/common";
import { LicenseBadge } from "@/components/dashboard/source-card";
import { Thumbnail } from "@/components/project/thumbnail";
import { summarizeSettings } from "@/components/settings/summary";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { JOB_KIND_LABELS } from "@/lib/api/constants";
import { useCapabilities } from "@/lib/api/hooks";
import type { ErrorInfo, JobRead, ProjectRead } from "@/lib/api/types";
import { formatDuration } from "@/lib/format";
import { formatClock, totalDuration } from "@/lib/source-ranges";
import { cn } from "@/lib/utils";

import { CommandSnippet } from "./copy-button";
import { CancelJobButton, canCancel, canRetry, ContinueJobButton, RetryJobButton } from "./job-actions";
import { StageList, stagesOf } from "./stage-list";
import { elapsedSeconds, formatElapsed, useNow } from "./use-now";

/** Error details panel: code, message and the structured `details` payload. */
export function ErrorDetails({ error, title }: { error: ErrorInfo; title?: string }) {
  const entries = Object.entries(error.details ?? {});
  return (
    <div role="alert" className="space-y-3 rounded-xl border border-destructive/25 bg-destructive/[0.06] p-4">
      <div className="flex items-start gap-3">
        <XCircle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
        <div className="min-w-0 flex-1 space-y-1">
          <p className="text-sm font-medium">{title ?? "Processing failed"}</p>
          <p className="text-sm break-words text-muted-foreground">{error.message}</p>
        </div>
        <code className="shrink-0 rounded-md border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
          {String(error.code)}
        </code>
      </div>
      {entries.length > 0 ? (
        <Collapsible>
          <CollapsibleTrigger className="text-xs text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline">
            Technical details
          </CollapsibleTrigger>
          <CollapsibleContent>
            <pre className="mt-2 max-h-56 overflow-auto rounded-lg border border-border bg-background/70 p-3 font-mono text-[11px] leading-relaxed text-muted-foreground">
              {JSON.stringify(error.details, null, 2)}
            </pre>
          </CollapsibleContent>
        </Collapsible>
      ) : null}
    </div>
  );
}

/** Recoverable LLM problem: explain, show the install / start command, offer Retry or Continue without AI. */
function AttentionPanel({ job }: { job: JobRead }) {
  const caps = useCapabilities();
  const error = job.error;
  const code = String(error?.code ?? "");
  const detailModel = typeof error?.details?.model === "string" ? (error.details.model as string) : null;
  const model = detailModel ?? caps.data?.llm.name ?? null;
  const openai = error?.details?.provider === "openai" || caps.data?.llm_provider === "openai";
  const notInstalled = code === "model_not_installed" || (caps.data?.ollama_reachable && caps.data && !caps.data.llm.installed);

  return (
    <div className="space-y-4 rounded-xl border border-warning/30 bg-warning/[0.06] p-4 sm:p-5">
      <div className="flex items-start gap-3">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-lg border border-warning/30 bg-warning/10 text-warning">
          <BrainCircuit className="size-4" aria-hidden />
        </div>
        <div className="min-w-0 space-y-1">
          <p className="text-sm font-semibold">{openai ? "The OpenAI API isn’t available" : "The local AI model isn’t available"}</p>
          <p className="text-sm text-muted-foreground">
            {error?.message ?? "The analysis stage needs the local LLM."} Everything up to this point is saved.
          </p>
        </div>
      </div>
      <div className="space-y-2 pl-0 sm:pl-12">
        {openai ? (
          <p className="text-xs text-muted-foreground">
            Fix it in{" "}
            <Link href="/settings" className="font-medium text-foreground underline-offset-4 hover:underline">
              Settings → AI provider
            </Link>{" "}
            (API key in the <span className="font-mono">.env</span> file, credit on platform.openai.com or another model),
            or switch back to the local model, then retry.
          </p>
        ) : notInstalled && model ? (
          <>
            <p className="text-xs text-muted-foreground">Install the model with Ollama, then retry:</p>
            <CommandSnippet command={`ollama pull ${model}`} />
          </>
        ) : (
          <>
            <p className="text-xs text-muted-foreground">Start Ollama (open the Ollama app or run the command below), then retry:</p>
            <CommandSnippet command="ollama serve" />
          </>
        )}
        <p className="text-xs text-muted-foreground">
          Or continue without AI: clips are selected from audio/visual signals only and marked as{" "}
          <span className="font-medium text-foreground">Signals only</span>.
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <RetryJobButton job={job} />
          <ContinueJobButton job={job} />
          <Button variant="ghost" asChild>
            <Link href="/settings">
              Check system status
              <ExternalLink aria-hidden />
            </Link>
          </Button>
        </div>
      </div>
    </div>
  );
}

function SideRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3 py-2 text-xs">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right text-foreground">{children}</span>
    </div>
  );
}

export interface ProcessingViewProps {
  project: ProjectRead;
  job: JobRead | null;
}

/** Live view of a pipeline / re-analysis job with the real stages reported by the backend. */
export function ProcessingView({ project, job }: ProcessingViewProps) {
  const active = !!job && (job.status === "queued" || job.status === "running");
  const now = useNow(active);
  const stages = stagesOf(job);
  const attention = job?.status === "needs_attention";
  const overall = job ? Math.min(1, Math.max(0, job.progress)) : 0;
  const elapsed = job ? elapsedSeconds(job.started_at, job.finished_at, now) : null;
  const current = job ? stages.find((s) => s.status === "running") : undefined;
  const doneCount = stages.filter((s) => s.status === "done" || s.status === "skipped").length;

  const headline = !job
    ? "Waiting for processing to start"
    : job.status === "queued"
      ? "Queued — waiting for the previous job to finish"
      : job.status === "running"
        ? current?.label ?? "Processing…"
        : attention
          ? "Paused — needs your attention"
          : job.status === "failed"
            ? "Processing failed"
            : job.status === "interrupted"
              ? "Interrupted — the app stopped while this job was running"
              : job.status === "cancelled"
                ? "Processing was cancelled"
                : "Finishing…";

  return (
    <div className="space-y-6">
      <PageHeader
        back={{ href: "/projects", label: "My projects" }}
        title={project.title}
        meta={job ? <StatusBadge status={job.status} /> : <StatusBadge status={project.status} />}
        description={
          job ? `${JOB_KIND_LABELS[job.kind]}${project.author ? ` · ${project.author}` : ""}` : project.author ?? undefined
        }
        actions={
          job ? (
            <>
              {canCancel(job) ? <CancelJobButton job={job} /> : null}
              {canRetry(job) && !attention ? <RetryJobButton job={job} /> : null}
            </>
          ) : null
        }
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="space-y-5">
          {attention && job ? <AttentionPanel job={job} /> : null}
          {job && !attention && job.error && (job.status === "failed" || job.status === "interrupted") ? (
            <ErrorDetails
              error={job.error}
              title={job.status === "interrupted" ? "Processing was interrupted" : undefined}
            />
          ) : null}
          {!job && project.error ? <ErrorDetails error={project.error} /> : null}

          <section className="rounded-xl border border-border bg-card p-4 sm:p-6" aria-labelledby="progress-title">
            <div className="mb-5 space-y-3">
              <div className="flex items-end justify-between gap-4">
                <div className="min-w-0">
                  <h2 id="progress-title" className="truncate text-base font-semibold" aria-live="polite">
                    {headline}
                  </h2>
                  <p className="mt-0.5 truncate text-xs text-muted-foreground" aria-live="polite">
                    {job?.status === "running" && job.message ? job.message : `${doneCount} of ${stages.length} stages complete`}
                  </p>
                </div>
                <div className="shrink-0 text-right">
                  <p className="text-2xl font-semibold tabular-nums">{Math.floor(overall * 100)}%</p>
                  {elapsed !== null ? (
                    <p className="flex items-center justify-end gap-1 text-[11px] text-muted-foreground tabular-nums">
                      <Clock className="size-3" aria-hidden />
                      {formatElapsed(elapsed)}
                    </p>
                  ) : null}
                </div>
              </div>
              <div
                className="h-2 overflow-hidden rounded-full bg-muted"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.floor(overall * 100)}
                aria-label="Overall progress"
              >
                <div
                  className={cn(
                    "relative h-full overflow-hidden rounded-full transition-[width] duration-500 ease-out",
                    job?.status === "failed" ? "bg-destructive" : attention ? "bg-warning" : "bg-primary",
                  )}
                  style={{ width: `${overall * 100}%` }}
                >
                </div>
              </div>
            </div>
            <StageList stages={stages} attention={attention} notes={importNotes(project)} />
          </section>
        </div>

        <aside className="space-y-4">
          <div className="overflow-hidden rounded-xl border border-border bg-card">
            <Thumbnail
              src={project.thumbnail_url ?? project.metadata?.thumbnail_url}
              alt=""
              className="aspect-video border-b border-border"
            />
            <div className="divide-y divide-border px-4 py-1">
              {project.author ? <SideRow label="Author">{project.author}</SideRow> : null}
              <SideRow label="Duration">{formatDuration(project.duration ?? project.media_info?.duration)}</SideRow>
              <SideRow label="Source">
                {project.source_url ? (
                  <a
                    href={project.source_url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  >
                    {project.source_type === "youtube" ? "YouTube" : "Web"}
                    <ExternalLink className="size-3" aria-hidden />
                  </a>
                ) : (
                  "Local file"
                )}
              </SideRow>
              {project.rights ? (
                <SideRow label="License">
                  <LicenseBadge rights={project.rights} />
                </SideRow>
              ) : null}
            </div>
          </div>

          <div className="space-y-3 rounded-xl border border-border bg-card p-4">
            <p className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <ListChecks className="size-3.5" aria-hidden />
              Settings
            </p>
            <div className="flex flex-wrap gap-1.5">
              {summarizeSettings(project.settings).map((s) => (
                <span key={s} className="rounded-md border border-border bg-surface-2/50 px-1.5 py-0.5 text-[11px] text-muted-foreground">
                  {s}
                </span>
              ))}
            </div>
            {project.instructions ? (
              <div className="space-y-1 border-t border-border pt-3">
                <p className="text-xs font-medium text-muted-foreground">Instructions</p>
                <p className="line-clamp-6 text-xs leading-relaxed whitespace-pre-line">{project.instructions}</p>
              </div>
            ) : null}
          </div>

          {active ? (
            <div className="flex items-start gap-2 px-1 text-xs text-muted-foreground">
              <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              <p>
                Processing continues in the background — you can leave this page and follow it in the{" "}
                <Link href="/queue" className="text-foreground underline-offset-4 hover:underline">
                  queue
                </Link>
                .
              </p>
            </div>
          ) : null}
          {job?.status === "interrupted" ? (
            <div className="flex items-start gap-2 px-1 text-xs text-muted-foreground">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
              <p>Completed stages are cached; retrying resumes from the first unfinished stage.</p>
            </div>
          ) : null}
        </aside>
      </div>
    </div>
  );
}

/** Import hint when only parts of the source are processed (settings.ranges, original time). */
function importNotes(project: ProjectRead): Partial<Record<string, string>> | undefined {
  const ranges = project.settings.ranges ?? [];
  if (ranges.length === 0) return undefined;
  const total = totalDuration(ranges);
  const long = (project.duration ?? 0) >= 3600;
  return {
    import: `Only the ${ranges.length} selected range${ranges.length === 1 ? "" : "s"} (${formatClock(total, long)} in total) ${ranges.length === 1 ? "is" : "are"} imported.`,
  };
}
