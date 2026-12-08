"use client";

import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Database,
  ExternalLink,
  FileVideo,
  Loader2,
  RotateCw,
  Scale,
  X,
} from "lucide-react";
import type { ReactNode } from "react";

import { Thumbnail } from "@/components/project/thumbnail";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import type { UploadState } from "@/lib/api/hooks";
import type { ProbeResponse, RightsAssessment } from "@/lib/api/types";
import { formatBytes, formatDuration } from "@/lib/format";
import { cn } from "@/lib/utils";

import { describeSourceError } from "./source-errors";

function formatUploadDate(d: string | null): string | null {
  if (!d || !/^\d{8}$/.test(d)) return null;
  const date = new Date(Number(d.slice(0, 4)), Number(d.slice(4, 6)) - 1, Number(d.slice(6, 8)));
  return date.toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" });
}

function compactNumber(n: number | null): string | null {
  if (n === null || !Number.isFinite(n)) return null;
  return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(n);
}

/** License pill colored by whether the license itself allows reuse. */
export function LicenseBadge({ rights, className }: { rights: RightsAssessment; className?: string }) {
  const ok = rights.reuse_allowed_by_license;
  // Local files carry a long explanatory label; the badge keeps it short and shows the full text on hover.
  const label = rights.license_kind === "local_file" ? "Local file" : rights.license_label;
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium",
        ok ? "border-success/30 bg-success/10 text-success" : "border-warning/30 bg-warning/10 text-warning",
        className,
      )}
      title={`${rights.license_label} — ${ok ? "the license allows reuse with attribution" : "the license doesn't grant reuse rights by itself"}`}
    >
      <Scale className="size-3 shrink-0" aria-hidden />
      <span className="truncate">{label}</span>
    </span>
  );
}

export function RightsNotices({ rights }: { rights: RightsAssessment }) {
  if (rights.download_permitted && rights.warnings.length === 0) return null;
  return (
    <div className="space-y-2">
      {!rights.download_permitted ? (
        <div className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2 text-xs">
          <Ban className="mt-0.5 size-3.5 shrink-0 text-destructive" aria-hidden />
          <p>
            <span className="font-medium text-foreground">This video can&apos;t be imported. </span>
            <span className="text-muted-foreground">{rights.blocking_reason ?? "Downloading is not permitted."}</span>
          </p>
        </div>
      ) : null}
      {rights.warnings.map((w) => (
        <div
          key={w}
          className="flex items-start gap-2 rounded-lg border border-warning/25 bg-warning/8 px-3 py-2 text-xs text-muted-foreground"
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
          <p>{w}</p>
        </div>
      ))}
    </div>
  );
}

function Meta({ children }: { children: ReactNode }) {
  return <span className="whitespace-nowrap">{children}</span>;
}

/** Probe result: thumbnail, title, author, duration, license and rights notices. */
export function SourceCard({ probe, onClear }: { probe: ProbeResponse; onClear: () => void }) {
  const m = probe.metadata;
  const meta = [
    m.view_count !== null ? `${compactNumber(m.view_count)} views` : null,
    formatUploadDate(m.upload_date),
    m.width && m.height ? `${m.width}×${m.height}` : null,
    m.filesize_approx ? `~${formatBytes(m.filesize_approx)}` : null,
  ].filter(Boolean) as string[];

  return (
    <div className="animate-fade-in-up space-y-3 rounded-xl border border-border bg-surface-2/30 p-3">
      <div className="flex gap-3.5">
        <div className="relative w-36 shrink-0 sm:w-48">
          <Thumbnail src={m.thumbnail_url} alt="" className="aspect-video rounded-lg border border-border" />
          {m.duration ? (
            <span className="absolute right-1.5 bottom-1.5 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10.5px] text-white tabular-nums">
              {formatDuration(m.duration)}
            </span>
          ) : null}
        </div>
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex items-start gap-2">
            <h3 className="line-clamp-2 flex-1 text-sm font-semibold leading-snug">{m.title}</h3>
            <Button variant="ghost" size="icon-xs" onClick={onClear} aria-label="Remove source" className="-mt-0.5 -mr-1">
              <X />
            </Button>
          </div>
          {m.author ? (
            <p className="truncate text-xs text-muted-foreground">
              {m.author_url ? (
                <a
                  href={m.author_url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="inline-flex items-center gap-1 transition-colors hover:text-foreground"
                >
                  {m.author}
                  <ExternalLink className="size-3" aria-hidden />
                </a>
              ) : (
                m.author
              )}
            </p>
          ) : null}
          {meta.length ? (
            <p className="flex flex-wrap gap-x-2 gap-y-0.5 text-[11px] text-muted-foreground tabular-nums">
              {meta.map((x, i) => (
                <Meta key={x}>
                  {i > 0 ? <span className="mr-2 text-muted-foreground/40">·</span> : null}
                  {x}
                </Meta>
              ))}
            </p>
          ) : null}
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            <LicenseBadge rights={probe.rights} />
            {probe.cached ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-border bg-muted/60 px-2 py-0.5 text-[11px] text-muted-foreground">
                <Database className="size-3" aria-hidden />
                Already imported
              </span>
            ) : null}
            {probe.rights.license_url ? (
              <a
                href={probe.rights.license_url}
                target="_blank"
                rel="noreferrer noopener"
                className="text-[11px] text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
              >
                License terms
              </a>
            ) : null}
          </div>
        </div>
      </div>
      <RightsNotices rights={probe.rights} />
    </div>
  );
}

/** Local upload: real byte progress while uploading, media details once probed by the backend. */
export function UploadCard({
  state,
  onCancel,
  onRetry,
  onClear,
}: {
  state: Exclude<UploadState, { status: "idle" }>;
  onCancel: () => void;
  onRetry: () => void;
  onClear: () => void;
}) {
  const file = state.file;
  let body: ReactNode = null;
  let icon: ReactNode = <FileVideo className="size-4" aria-hidden />;

  if (state.status === "uploading") {
    const { loaded, total, fraction } = state.progress;
    const sent = fraction >= 1;
    icon = <Loader2 className="size-4 animate-spin text-primary" aria-hidden />;
    body = (
      <div className="space-y-1.5">
        <Progress value={fraction * 100} className="h-1.5" aria-label="Upload progress" />
        <p className="flex justify-between text-[11px] text-muted-foreground tabular-nums">
          <span>{sent ? "Checking the file with FFprobe…" : `${formatBytes(loaded)} of ${formatBytes(total)}`}</span>
          <span>{Math.floor(fraction * 100)}%</span>
        </p>
      </div>
    );
  } else if (state.status === "done") {
    const mi = state.result.media_info;
    icon = <CheckCircle2 className="size-4 text-success" aria-hidden />;
    body = mi ? (
      <p className="flex flex-wrap gap-x-2 text-[11px] text-muted-foreground tabular-nums">
        <span>{formatDuration(mi.duration)}</span>
        <span className="text-muted-foreground/40">·</span>
        <span>
          {mi.width}×{mi.height}
        </span>
        <span className="text-muted-foreground/40">·</span>
        <span>{Math.round(mi.fps)} fps</span>
        <span className="text-muted-foreground/40">·</span>
        <span>{mi.has_audio ? "Audio" : "No audio track"}</span>
      </p>
    ) : (
      <p className="text-[11px] text-warning">Uploaded, but the backend couldn&apos;t read media details.</p>
    );
  } else if (state.status === "error") {
    const e = describeSourceError(state.error);
    icon = <AlertTriangle className="size-4 text-destructive" aria-hidden />;
    body = (
      <p className="text-[11px] text-muted-foreground">
        <span className="font-medium text-destructive">{e.title}. </span>
        {e.description}
      </p>
    );
  } else if (state.status === "cancelled") {
    icon = <Ban className="size-4 text-muted-foreground" aria-hidden />;
    body = <p className="text-[11px] text-muted-foreground">Upload cancelled.</p>;
  }

  return (
    <div className="animate-fade-in-up flex items-start gap-3 rounded-xl border border-border bg-surface-2/30 p-3">
      <div className="flex size-9 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-2 text-muted-foreground">
        {icon}
      </div>
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-baseline justify-between gap-2">
          <p className="truncate text-sm font-medium">{file.name}</p>
          <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">{formatBytes(file.size)}</span>
        </div>
        {body}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {state.status === "uploading" ? (
          <Button variant="outline" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        ) : (
          <>
            {state.status === "error" || state.status === "cancelled" ? (
              <Button variant="outline" size="sm" onClick={onRetry}>
                <RotateCw aria-hidden />
                Retry
              </Button>
            ) : null}
            <Button variant="ghost" size="icon-sm" onClick={onClear} aria-label="Remove file">
              <X />
            </Button>
          </>
        )}
      </div>
    </div>
  );
}
