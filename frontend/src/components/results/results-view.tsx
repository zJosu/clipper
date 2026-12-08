"use client";

import {
  AlertTriangle,
  ChevronLeft,
  Clapperboard,
  Clock,
  ExternalLink,
  Info,
  Languages,
  MicOff,
  MoreHorizontal,
  Scale,
  Sparkles,
  Trash2,
  Video,
  Waves,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";

import { ErrorDetails } from "@/components/processing/processing-view";
import { RetryJobButton } from "@/components/processing/job-actions";
import { DeleteProjectDialog } from "@/components/project/delete-project-dialog";
import { Thumbnail } from "@/components/project/thumbnail";
import { languageLabel } from "@/components/settings/languages";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { JobRead, ProjectRead } from "@/lib/api/types";
import { formatDuration, relativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

import { ClipsTab } from "./clips-tab";
import { ReanalyzeDialog } from "./reanalyze-dialog";
import { RightsTab } from "./rights-tab";
import { SourceTab } from "./source-tab";

type Tab = "clips" | "source" | "rights";

function SelectionModeBadge({ mode }: { mode: ProjectRead["selection_mode"] }) {
  if (!mode) return null;
  const ai = mode === "ai";
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1 rounded-full border px-2 text-[11px] font-medium",
        ai ? "border-primary/30 bg-primary/10 text-primary" : "border-border bg-muted/60 text-muted-foreground",
      )}
      title={
        ai
          ? "Clips were selected by the local LLM from the transcript and visual signals"
          : "Clips were selected from audio/visual signals only, without the LLM"
      }
    >
      {ai ? <Sparkles className="size-3" aria-hidden /> : <Waves className="size-3" aria-hidden />}
      {ai ? "AI" : "Signals only"}
    </span>
  );
}

function Fact({ icon: Icon, children }: { icon: typeof Clock; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <Icon className="size-3.5" aria-hidden />
      {children}
    </span>
  );
}

export function ResultsView({ project, job }: { project: ProjectRead; job: JobRead | null }) {
  const router = useRouter();
  const [tab, setTab] = useState<Tab>("clips");
  const [deleting, setDeleting] = useState(false);
  const lastFailed =
    job && (job.status === "failed" || job.status === "cancelled" || job.status === "interrupted") ? job : null;

  return (
    <div className="space-y-6">
      {/* ------------------------------------------------------------ header */}
      <header className="space-y-4">
        <Link
          href="/projects"
          className="-ml-1 inline-flex items-center gap-0.5 rounded-md px-1 text-xs font-medium text-muted-foreground transition-colors duration-150 hover:text-foreground"
        >
          <ChevronLeft className="size-3.5" aria-hidden />
          My projects
        </Link>
        <div className="flex flex-col gap-4 md:flex-row md:items-start">
          <Thumbnail
            src={project.thumbnail_url ?? project.metadata?.thumbnail_url}
            alt=""
            className="hidden aspect-video w-44 shrink-0 rounded-lg border border-border md:block"
          />
          <div className="min-w-0 flex-1 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="min-w-0 text-xl font-semibold tracking-tight sm:text-2xl">{project.title}</h1>
              <SelectionModeBadge mode={project.selection_mode} />
            </div>
            {project.author ? (
              <p className="text-sm text-muted-foreground">
                {project.metadata?.author_url ? (
                  <a
                    href={project.metadata.author_url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="underline-offset-4 transition-colors hover:text-foreground hover:underline"
                  >
                    {project.author}
                  </a>
                ) : (
                  project.author
                )}
              </p>
            ) : null}
            <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
              <Fact icon={Clock}>{formatDuration(project.duration ?? project.media_info?.duration)}</Fact>
              <Fact icon={Clapperboard}>
                {project.clip_count} clip{project.clip_count === 1 ? "" : "s"}
              </Fact>
              {project.transcript_language ? (
                <Fact icon={Languages}>{languageLabel(project.transcript_language)}</Fact>
              ) : null}
              {project.media_info && !project.media_info.has_audio ? (
                <Fact icon={MicOff}>No audio track (no subtitles)</Fact>
              ) : project.has_speech === false ? (
                <Fact icon={MicOff}>No speech detected</Fact>
              ) : null}
              <span title={project.updated_at}>Updated {relativeTime(project.updated_at)}</span>
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <ReanalyzeDialog project={project} />
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="icon" aria-label="More project actions">
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-48">
                {project.source_url ? (
                  <DropdownMenuItem asChild>
                    <a href={project.source_url} target="_blank" rel="noreferrer noopener">
                      <ExternalLink aria-hidden />
                      Open original
                    </a>
                  </DropdownMenuItem>
                ) : null}
                <DropdownMenuItem onSelect={() => setTab("source")}>
                  <Video aria-hidden />
                  Extract manually
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
                  <Trash2 aria-hidden />
                  Delete project
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        {lastFailed ? (
          lastFailed.error ? (
            <div className="space-y-2">
              <ErrorDetails
                error={lastFailed.error}
                title={lastFailed.kind === "reanalyze" ? "The last re-analysis didn't finish" : undefined}
              />
              <div className="flex justify-end">
                <RetryJobButton job={lastFailed} size="sm" variant="outline" />
              </div>
            </div>
          ) : (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border bg-surface-2/40 px-3 py-2 text-sm">
              <p className="text-muted-foreground">
                The last re-analysis was {lastFailed.status}. The clips below are from the previous run.
              </p>
              <RetryJobButton job={lastFailed} size="sm" variant="outline" />
            </div>
          )
        ) : null}

        {project.analysis_warnings.length > 0 || project.selection_mode === "signals_only" ? (
          <ul className="space-y-1.5">
            {project.selection_mode === "signals_only" ? (
              <li className="flex items-start gap-2 rounded-lg border border-border bg-surface-2/40 px-3 py-2 text-xs text-muted-foreground">
                <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                These clips were chosen from audio and visual signals only (no LLM). Titles and rationales are
                generic; re-analyze once the local model is available for AI selection.
              </li>
            ) : null}
            {project.analysis_warnings.map((w) => (
              <li
                key={w}
                className="flex items-start gap-2 rounded-lg border border-warning/25 bg-warning/[0.06] px-3 py-2 text-xs text-muted-foreground"
              >
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
                {w}
              </li>
            ))}
          </ul>
        ) : null}
      </header>

      {/* ------------------------------------------------------------ tabs */}
      <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="gap-5">
        <TabsList variant="line" className="w-full justify-start border-b border-border pb-0">
          <TabsTrigger value="clips" className="flex-none px-3">
            <Clapperboard aria-hidden />
            Clips
            <span className="rounded-full bg-muted px-1.5 text-[11px] text-muted-foreground tabular-nums">
              {project.clip_count}
            </span>
          </TabsTrigger>
          <TabsTrigger value="source" className="flex-none px-3">
            <Video aria-hidden />
            Source
          </TabsTrigger>
          <TabsTrigger value="rights" className="flex-none px-3">
            <Scale aria-hidden />
            <span className="hidden sm:inline">Rights &amp; attribution</span>
            <span className="sm:hidden">Rights</span>
          </TabsTrigger>
        </TabsList>
        <TabsContent value="clips">
          <ClipsTab project={project} onGoToSource={() => setTab("source")} />
        </TabsContent>
        <TabsContent value="source">
          <SourceTab project={project} />
        </TabsContent>
        <TabsContent value="rights">
          <RightsTab project={project} />
        </TabsContent>
      </Tabs>

      <DeleteProjectDialog
        project={project}
        open={deleting}
        onOpenChange={setDeleting}
        onDeleted={() => router.push("/projects")}
      />
    </div>
  );
}
