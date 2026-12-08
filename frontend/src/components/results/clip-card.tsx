"use client";

import {
  Check,
  Download,
  FileDown,
  Hand,
  Loader2,
  MessageSquareText,
  MoreHorizontal,
  PenLine,
  Play,
  RefreshCw,
  RotateCcw,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Volume2,
  Waves,
  ZoomIn,
} from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { toast } from "sonner";

import { StatusBadge, Timestamp } from "@/components/common";
import { Thumbnail } from "@/components/project/thumbnail";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { mediaUrl, subtitlesUrl } from "@/lib/api/client";
import { useDeleteClip, useRenderPreview, useUpdateClip } from "@/lib/api/hooks";
import type { ClipRead, SourceRangeMap } from "@/lib/api/types";
import { formatDuration } from "@/lib/format";
import { hasPartialSource, workSpanToOrig } from "@/lib/source-ranges";
import { cn } from "@/lib/utils";

import { editorHref, useStartExport } from "./clip-actions";
import { hasPublishTexts } from "./publish-texts";
import { PublishTextsDialog } from "./publish-texts-dialog";
import { ScorePopover } from "./score-popover";

export function categoryLabel(category: string): string {
  if (!category) return "Uncategorized";
  const s = category.replace(/[_-]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function aspectStyle(clip: ClipRead): string {
  const [w, h] = clip.export_settings.aspect_ratio.split(":");
  return `${w} / ${h}`;
}

export interface ClipCardProps {
  clip: ClipRead;
  selected: boolean;
  onSelectedChange: (selected: boolean) => void;
  /** Show the project title (library view). */
  showProject?: boolean;
  /** Project work→original time map: timestamps are shown in ORIGINAL video time. */
  sourceRanges?: SourceRangeMap[];
  className?: string;
}

/** Vertical clip card: hover-to-play preview, scores, rationale and actions. */
export function ClipCard({ clip, selected, onSelectedChange, showProject, sourceRanges, className }: ClipCardProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [withSound, setWithSound] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const orig = workSpanToOrig(clip.start, clip.end, sourceRanges);
  const partial = hasPartialSource(sourceRanges);
  const hookCount = clip.overlays.filter((o) => o.kind === "hook").length;
  const zoomCount = clip.zooms.length;
  const textsReady = hasPublishTexts(clip.publish);

  const update = useUpdateClip({ optimistic: true });
  const preview = useRenderPreview();
  const del = useDeleteClip();
  const { start: startExport, pending: exporting } = useStartExport();

  const previewSrc = mediaUrl(clip.preview_url);
  const href = editorHref(clip);

  const onHoverStart = () => {
    const v = videoRef.current;
    if (!v || withSound) return;
    v.muted = true;
    void v.play().catch(() => undefined);
  };
  const onHoverEnd = () => {
    const v = videoRef.current;
    if (!v || withSound) return;
    v.pause();
    v.currentTime = 0;
  };
  const togglePlay = () => {
    const v = videoRef.current;
    if (!v) return;
    if (withSound && !v.paused) {
      v.pause();
      setWithSound(false);
      return;
    }
    v.muted = false;
    setWithSound(true);
    void v.play().catch(() => undefined);
  };

  const exportBlocked = !clip.reviewed;

  return (
    <article
      className={cn(
        "group/clip relative flex flex-col overflow-hidden rounded-xl border bg-card transition-[border-color,box-shadow] duration-200",
        selected ? "border-primary/60 ring-1 ring-primary/30" : "border-border hover:border-foreground/15",
        clip.status === "rejected" && !selected && "opacity-70 hover:opacity-100",
        className,
      )}
    >
      {/* ------------------------------------------------------------ media */}
      <div
        className="relative overflow-hidden bg-black"
        style={{ aspectRatio: aspectStyle(clip) }}
        onMouseEnter={onHoverStart}
        onMouseLeave={onHoverEnd}
      >
        {previewSrc ? (
          <>
            <video
              key={previewSrc}
              ref={videoRef}
              src={previewSrc}
              poster={mediaUrl(clip.thumbnail_url) ?? undefined}
              preload="none"
              playsInline
              loop
              muted
              onPlay={() => setPlaying(true)}
              onPause={() => setPlaying(false)}
              className="absolute inset-0 size-full object-cover"
            />
            <button
              type="button"
              onClick={togglePlay}
              aria-label={withSound && playing ? `Pause ${clip.title}` : `Play ${clip.title} with sound`}
              className="absolute inset-0 z-[1] flex items-center justify-center outline-none focus-visible:ring-3 focus-visible:ring-ring/60 focus-visible:ring-inset"
            >
              <span
                className={cn(
                  "flex size-11 items-center justify-center rounded-full bg-black/55 text-white backdrop-blur-sm transition-[opacity,transform] duration-200",
                  playing ? "scale-90 opacity-0" : "opacity-100 group-hover/clip:scale-90 group-hover/clip:opacity-0",
                )}
              >
                <Play className="ml-0.5 size-5 fill-current" aria-hidden />
              </span>
            </button>
            {withSound && playing ? (
              <span className="pointer-events-none absolute right-2 bottom-2 z-[2] flex size-6 items-center justify-center rounded-full bg-black/60 text-white">
                <Volume2 className="size-3.5" aria-hidden />
              </span>
            ) : null}
          </>
        ) : (
          <>
            <Thumbnail src={clip.thumbnail_url} alt="" className="absolute inset-0" />
            <div className="absolute inset-0 z-[1] flex flex-col items-center justify-center gap-2 bg-black/50 p-3 text-center">
              <p className="text-xs text-white/80">No preview rendered</p>
              <Button
                size="xs"
                variant="secondary"
                onClick={() => preview.mutate(clip.id, { onSuccess: () => toast.success("Preview render queued") })}
                disabled={preview.isPending}
              >
                {preview.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}
                Render preview
              </Button>
            </div>
          </>
        )}

        {/* overlays */}
        <div className="pointer-events-none absolute inset-x-0 top-0 z-[2] flex items-start justify-between gap-2 bg-gradient-to-b from-black/50 to-transparent p-2">
          <div className="pointer-events-auto flex items-center rounded-md bg-black/40 p-1 backdrop-blur-sm">
            <Checkbox
              checked={selected}
              onCheckedChange={(c) => onSelectedChange(c === true)}
              aria-label={`Select ${clip.title}`}
              className="border-white/50 bg-black/20"
            />
          </div>
          {/* manual cuts are not analysed, so they carry no heuristic scores */}
          {clip.origin === "manual" ? null : <ScorePopover scores={clip.scores} className="pointer-events-auto" />}
        </div>
        <div className="pointer-events-none absolute inset-x-0 bottom-0 z-[2] flex items-end gap-1.5 bg-gradient-to-t from-black/60 to-transparent p-2 pt-6">
          <span className="rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10.5px] text-white tabular-nums">
            {formatDuration(clip.duration)}
          </span>
          {clip.preview_stale && previewSrc ? (
            <span className="rounded bg-warning/90 px-1.5 py-0.5 text-[10.5px] font-medium text-black">Preview outdated</span>
          ) : null}
        </div>
      </div>

      {/* ------------------------------------------------------------ body */}
      <div className="flex flex-1 flex-col gap-2 p-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {clip.status !== "proposed" ? <StatusBadge status={clip.status} /> : null}
          {clip.reviewed ? (
            <span className="inline-flex h-5 items-center gap-1 rounded-full border border-success/30 bg-success/10 px-2 text-[11px] font-medium text-success">
              <Check className="size-3" aria-hidden />
              Reviewed
            </span>
          ) : null}
          {clip.category ? (
            <Badge variant="outline" className="h-5 text-[11px] font-normal text-muted-foreground">
              {categoryLabel(clip.category)}
            </Badge>
          ) : null}
          {clip.origin !== "ai" ? (
            <Badge variant="outline" className="h-5 gap-1 text-[11px] font-normal text-muted-foreground">
              {clip.origin === "manual" ? <Hand aria-hidden /> : <Waves aria-hidden />}
              {clip.origin === "manual" ? "Manual" : "Signals"}
            </Badge>
          ) : (
            <Badge variant="outline" className="h-5 gap-1 border-primary/25 text-[11px] font-normal text-primary">
              <Sparkles aria-hidden />
              AI
            </Badge>
          )}
          {hookCount ? (
            <Badge variant="outline" className="h-5 text-[11px] font-normal text-muted-foreground" title="Hook text overlay">
              Hook
            </Badge>
          ) : null}
          {zoomCount ? (
            <Badge
              variant="outline"
              className="h-5 gap-1 text-[11px] font-normal text-muted-foreground tabular-nums"
              title={`${zoomCount} punch-in zoom${zoomCount === 1 ? "" : "s"}`}
            >
              <ZoomIn aria-hidden />
              {zoomCount}
            </Badge>
          ) : null}
          {textsReady ? (
            <button
              type="button"
              onClick={() => setPublishOpen(true)}
              className="inline-flex h-5 items-center gap-1 rounded-full border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
              title="Publish texts ready"
            >
              <MessageSquareText className="size-3" aria-hidden />
              Texts
            </button>
          ) : null}
        </div>

        <h3 className="line-clamp-2 text-sm font-medium leading-snug" title={clip.title}>
          {clip.title}
        </h3>
        <div className="flex items-center gap-2 text-muted-foreground">
          <Timestamp
            seconds={orig.start}
            end={orig.end}
            decimals={0}
            title={partial ? "Time in the original video (this project processed only part of it)" : "Time in the source video"}
          />
          {showProject && clip.project_title ? (
            <Link
              href={`/projects/${clip.project_id}`}
              className="min-w-0 truncate text-xs underline-offset-4 transition-colors hover:text-foreground hover:underline"
            >
              {clip.project_title}
            </Link>
          ) : null}
        </div>

        {clip.rationale ? (
          <div className="text-xs leading-relaxed text-muted-foreground">
            <p className={cn(!expanded && "line-clamp-2")}>{clip.rationale}</p>
            {clip.rationale.length > 110 ? (
              <button
                type="button"
                onClick={() => setExpanded((e) => !e)}
                className="mt-0.5 font-medium text-foreground/80 underline-offset-4 transition-colors hover:text-foreground hover:underline"
                aria-expanded={expanded}
              >
                {expanded ? "Show less" : "Show more"}
              </button>
            ) : null}
          </div>
        ) : null}

        {/* actions */}
        <div className="mt-auto flex items-center gap-1.5 pt-1">
          <Button variant="secondary" size="sm" asChild className="flex-1">
            <Link href={href}>
              <PenLine aria-hidden />
              <span className="max-[480px]:sr-only">Edit</span>
            </Link>
          </Button>
          {clip.export_url ? (
            <Button variant="outline" size="sm" asChild className="flex-1">
              <a href={mediaUrl(clip.export_url)} download>
                <FileDown aria-hidden />
                <span className="max-[480px]:sr-only">Download</span>
              </a>
            </Button>
          ) : (
            <Tooltip>
              <TooltipTrigger asChild>
                {/* span keeps the tooltip working while the button is disabled */}
                <span className="flex flex-1" tabIndex={exportBlocked ? 0 : -1}>
                  <Button
                    variant="outline"
                    size="sm"
                    className="w-full"
                    disabled={exportBlocked || exporting}
                    onClick={() => void startExport([clip])}
                  >
                    {exporting ? <Loader2 className="animate-spin" aria-hidden /> : <Download aria-hidden />}
                    <span className="max-[480px]:sr-only">Export</span>
                  </Button>
                </span>
              </TooltipTrigger>
              <TooltipContent>
                {exportBlocked ? "Review the clip in the editor before exporting" : "Render at full quality"}
              </TooltipContent>
            </Tooltip>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" aria-label={`More actions for ${clip.title}`}>
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-52">
              {clip.status !== "approved" && clip.status !== "exported" ? (
                <DropdownMenuItem onSelect={() => update.mutate({ id: clip.id, patch: { status: "approved" } })}>
                  <ThumbsUp aria-hidden />
                  Approve
                </DropdownMenuItem>
              ) : null}
              {clip.status !== "rejected" ? (
                <DropdownMenuItem onSelect={() => update.mutate({ id: clip.id, patch: { status: "rejected" } })}>
                  <ThumbsDown aria-hidden />
                  Reject
                </DropdownMenuItem>
              ) : null}
              {clip.status === "approved" || clip.status === "rejected" ? (
                <DropdownMenuItem onSelect={() => update.mutate({ id: clip.id, patch: { status: "proposed" } })}>
                  <RotateCcw aria-hidden />
                  Reset to proposed
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => setPublishOpen(true)}>
                <MessageSquareText aria-hidden />
                Publish texts…
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() => preview.mutate(clip.id, { onSuccess: () => toast.success("Preview render queued") })}
              >
                <RefreshCw aria-hidden />
                {clip.preview_url ? "Re-render preview" : "Render preview"}
              </DropdownMenuItem>
              {clip.subtitle_track && clip.subtitle_track.cues.length > 0 ? (
                <DropdownMenuItem asChild>
                  <a href={subtitlesUrl(clip.id, "srt")} download>
                    <FileDown aria-hidden />
                    Download subtitles (.srt)
                  </a>
                </DropdownMenuItem>
              ) : null}
              {clip.export_url && clip.reviewed ? (
                <DropdownMenuItem onSelect={() => void startExport([clip])}>
                  <Download aria-hidden />
                  Export again
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => setConfirmDelete(true)}>
                <Trash2 aria-hidden />
                Delete clip
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {publishOpen ? <PublishTextsDialog clip={clip} open={publishOpen} onOpenChange={setPublishOpen} /> : null}

      <AlertDialog open={confirmDelete} onOpenChange={(o) => !del.isPending && setConfirmDelete(o)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this clip?</AlertDialogTitle>
            <AlertDialogDescription>
              “{clip.title}” and its rendered preview{clip.export_url ? " and export" : ""} will be removed. The source
              video is not affected.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={del.isPending}>Cancel</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={del.isPending}
              onClick={() =>
                del.mutate(
                  { id: clip.id, projectId: clip.project_id },
                  { onSuccess: () => setConfirmDelete(false) },
                )
              }
            >
              {del.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Trash2 aria-hidden />}
              Delete clip
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </article>
  );
}
