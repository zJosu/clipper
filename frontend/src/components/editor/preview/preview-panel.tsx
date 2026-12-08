"use client";

import { Clapperboard, Grid2x2Check, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Toggle } from "@/components/ui/toggle";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { mediaUrl } from "@/lib/api/client";
import { aspectRatio, outputSize } from "@/lib/geometry";
import { cn } from "@/lib/utils";

import { useDraft, useDraftState, useEditor } from "../editor-context";
import { LivePreview } from "./live-preview";

function useElementSize<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize((prev) => (prev && prev.w === width && prev.h === height ? prev : { w: width, h: height }));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, size] as const;
}

/** Centre column: live (CSS) or rendered (FFmpeg) vertical preview with safe-zone guides. */
export function PreviewPanel() {
  const { ui, jobs } = useEditor();
  const { base } = useDraftState();
  const draft = useDraft();
  const [stageRef, stage] = useElementSize<HTMLDivElement>();
  const [aw, ah] = aspectRatio(draft.export_settings.aspect_ratio);
  const out = outputSize(draft.export_settings.aspect_ratio, draft.export_settings.resolution);

  let frame: { w: number; h: number } | null = null;
  if (stage && stage.w > 0 && stage.h > 0) {
    const s = Math.min(stage.w / aw, stage.h / ah);
    frame = { w: Math.floor(aw * s), h: Math.floor(ah * s) };
  }

  const rendered = ui.previewMode === "rendered";
  const previewJob = jobs.preview;
  const renderingNow = jobs.rendering;

  return (
    <section aria-label="Vertical preview" className="flex min-h-0 min-w-0 flex-1 flex-col bg-surface">
      <div className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-border px-3">
        <ToggleGroup
          type="single"
          size="sm"
          variant="outline"
          value={ui.previewMode}
          onValueChange={(v) => v && ui.setPreviewMode(v as "live" | "rendered")}
          aria-label="Preview mode"
        >
          <ToggleGroupItem value="live" className="px-2.5 text-xs">
            Live
          </ToggleGroupItem>
          <ToggleGroupItem value="rendered" className="px-2.5 text-xs">
            Rendered
          </ToggleGroupItem>
        </ToggleGroup>
        <div className="flex items-center gap-1.5">
          {base.preview_url && base.preview_stale ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge variant="outline" className="border-warning/30 bg-warning/10 text-[10px] text-warning">
                  Out of date
                </Badge>
              </TooltipTrigger>
              <TooltipContent>The rendered preview doesn&apos;t include your latest saved changes.</TooltipContent>
            </Tooltip>
          ) : null}
          <Tooltip>
            <TooltipTrigger asChild>
              <Toggle
                size="sm"
                pressed={ui.showSafeZones}
                onPressedChange={ui.setShowSafeZones}
                aria-label="Safe-zone guides"
                className="size-7 min-w-7 px-0"
              >
                <Grid2x2Check aria-hidden />
              </Toggle>
            </TooltipTrigger>
            <TooltipContent>Safe-zone guides (G)</TooltipContent>
          </Tooltip>
        </div>
      </div>

      <div ref={stageRef} className="relative min-h-[320px] flex-1 overflow-hidden p-4 sm:min-h-[420px]">
        {frame ? (
          <div
            className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-lg shadow-2xl ring-1 shadow-black/60 ring-white/10"
            style={{ width: frame.w, height: frame.h }}
          >
            <div className={cn("absolute inset-0", rendered && "invisible")}>
              <LivePreview frameW={frame.w} frameH={frame.h} />
            </div>
            {rendered ? <RenderedPreview /> : null}
          </div>
        ) : null}
      </div>

      <div className="flex h-9 shrink-0 items-center justify-between gap-2 border-t border-border px-3 text-[11px] text-muted-foreground">
        <span className="truncate">
          {draft.export_settings.aspect_ratio} ·{" "}
          <span className="tabular-nums">
            {out.w}×{out.h}
          </span>
        </span>
        {renderingNow ? (
          <span className="flex min-w-0 items-center gap-2">
            <Loader2 className="size-3 animate-spin text-primary" aria-hidden />
            <span className="truncate">{previewJob?.message || "Rendering preview…"}</span>
            {previewJob ? (
              <span className="tabular-nums text-foreground">{Math.round(previewJob.progress * 100)}%</span>
            ) : null}
          </span>
        ) : (
          <span className="truncate" title={rendered ? undefined : "The live preview uses the same crop geometry as the FFmpeg render"}>
            {rendered ? "FFmpeg output" : "Live preview"}
          </span>
        )}
      </div>
      {renderingNow && previewJob ? <Progress value={previewJob.progress * 100} className="h-0.5 rounded-none" /> : null}
    </section>
  );
}

/** The actual FFmpeg preview file, synced to the master clock (clip-relative). */
function RenderedPreview() {
  const { controller, jobs } = useEditor();
  const { base, draft } = useDraftState();
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const url = mediaUrl(base.preview_url);
  const start = draft.start;
  const duration = base.duration;

  useEffect(() => {
    if (!video) return;
    // the rendered file carries the real output audio (volume boost, loudness normalization, cut silences)
    return controller.addFollower({ el: video, offset: () => start, bounds: () => [0, duration], audio: true });
  }, [video, controller, start, duration]);

  if (!url) {
    return (
      <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/90 p-6 text-center">
        <div className="flex size-10 items-center justify-center rounded-xl border border-border bg-surface-2 text-muted-foreground">
          <Clapperboard className="size-5" aria-hidden />
        </div>
        <div>
          <p className="text-sm font-medium text-foreground">No rendered preview yet</p>
          <p className="mt-1 text-xs text-muted-foreground">Render one to check the real FFmpeg output.</p>
        </div>
        <Button size="sm" onClick={() => void jobs.renderPreview()} disabled={jobs.rendering}>
          {jobs.rendering ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}
          Render preview
        </Button>
      </div>
    );
  }
  return (
    <div className="absolute inset-0 bg-black">
      <video
        key={url}
        ref={setVideo}
        src={url}
        muted
        playsInline
        preload="auto"
        className="size-full object-contain"
        aria-label="Rendered preview"
      />
      {draft.export_settings.remove_silences ? (
        <p className="absolute inset-x-2 bottom-2 rounded-md bg-black/70 px-2 py-1 text-center text-[10px] text-muted-foreground">
          Silences are removed in the render, so its timing drifts from the timeline.
        </p>
      ) : null}
    </div>
  );
}
