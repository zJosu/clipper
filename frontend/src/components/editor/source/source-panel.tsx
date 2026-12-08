"use client";

import { Move, SquarePlus } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import { Button } from "@/components/ui/button";

import { REFRAME_METHOD_LABELS } from "@/lib/api/constants";
import type { SplitRegion } from "@/lib/api/types";
import {
  aspectRatio,
  centerForTopLeft,
  clamp,
  cropAt,
  outputSize,
  splitLayout,
  type Rect,
} from "@/lib/geometry";
import { formatTimestamp } from "@/lib/format";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { usePlayerSelector } from "../player-controller";
import { useEditorActions } from "../use-editor-actions";

function useStageRect(W: number, H: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [rect, setRect] = useState<Rect | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width <= 0 || height <= 0) return;
      const s = Math.min(width / W, height / H);
      const w = W * s;
      const h = H * s;
      const next = { x: (width - w) / 2, y: (height - h) / 2, w, h };
      setRect((prev) =>
        prev && Math.abs(prev.w - next.w) < 0.5 && Math.abs(prev.h - next.h) < 0.5 && Math.abs(prev.x - next.x) < 0.5
          ? prev
          : next,
      );
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [W, H]);
  return [ref, rect] as const;
}

/** Left column: the original source (master player, with audio) and the framing overlay. */
export function SourcePanel() {
  const { controller, source, project, ui } = useEditor();
  const draft = useDraft();
  const [stageRef, rect] = useStageRect(source.width, source.height);
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);

  // the source panel shows the source frame of the program playhead (muted follower on the source time base)
  useEffect(() => {
    if (!video) return;
    return controller.addFollower({ el: video, timebase: "source" });
  }, [video, controller]);
  const srcLabel = usePlayerSelector(controller, (c) => Math.floor(c.sourceTime() * 10) / 10);

  const method = draft.reframe.method;
  const hint =
    method === "split"
      ? "Drag the regions to frame each panel"
      : method === "fit"
        ? "The whole frame is shown"
        : method === "manual"
          ? "Drag the frame to reposition"
          : "Drag the frame to switch to Manual";

  return (
    <section aria-label="Source video" className="flex min-h-0 min-w-0 flex-1 flex-col bg-surface">
      <div className="flex h-11 shrink-0 items-center justify-between gap-3 border-b border-border px-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="text-xs font-semibold text-foreground">Source</span>
          <span className="truncate text-[11px] text-muted-foreground tabular-nums">
            {source.width}×{source.height} · {Math.round(source.fps * 100) / 100} fps
            {project.title ? ` · ${project.title}` : ""}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <span className="hidden items-center gap-1.5 text-[11px] whitespace-nowrap text-muted-foreground 2xl:flex">
            <Move className="size-3" aria-hidden />
            {hint}
          </span>
          <span className="hidden font-mono text-[10px] text-muted-foreground tabular-nums sm:inline" title="Source time of the frame shown">
            {formatTimestamp(srcLabel, { decimals: 1 })}
          </span>
          <Button size="xs" variant="outline" onClick={() => ui.setFragmentOpen(true)}>
            <SquarePlus aria-hidden /> Add fragment
          </Button>
        </div>
      </div>
      <div ref={stageRef} className="relative min-h-[200px] flex-1 overflow-hidden bg-black sm:min-h-[260px]">
        <video
          ref={setVideo}
          src={source.url}
          muted
          playsInline
          preload="auto"
          disablePictureInPicture
          className="absolute object-fill"
          style={rect ? { left: rect.x, top: rect.y, width: rect.w, height: rect.h } : { inset: 0, opacity: 0 }}
          aria-label="Source video"
        />
        {rect ? <FramingOverlay rect={rect} /> : null}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------------------------------------ overlay
function FramingOverlay({ rect }: { rect: Rect }) {
  const draft = useDraft();
  const method = draft.reframe.method;
  return (
    <div
      className="absolute"
      style={{ left: rect.x, top: rect.y, width: rect.w, height: rect.h }}
      data-framing-overlay=""
    >
      {method === "fit" ? (
        <div className="pointer-events-none absolute inset-0 ring-2 ring-primary/80 ring-inset">
          <span className="absolute top-2 left-2 rounded bg-primary-solid px-1.5 py-0.5 text-[10px] font-semibold text-primary-foreground">
            Fit · whole frame
          </span>
        </div>
      ) : method === "split" ? (
        <SplitRegions rect={rect} />
      ) : (
        <CropWindow rect={rect} />
      )}
    </div>
  );
}

/** Crop window of center / smart / manual, following the playhead (DOM updates per frame). */
function CropWindow({ rect }: { rect: Rect }) {
  const { controller, source, store, ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const boxRef = useRef<HTMLDivElement>(null);
  const plan = draft.reframe;
  const W = source.width;
  const H = source.height;
  const [aw, ah] = aspectRatio(draft.export_settings.aspect_ratio);
  const sx = rect.w / W;
  const sy = rect.h / H;

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    return controller.onFrame((time) => {
      const c = cropAt(plan, W, H, aw, ah, time);
      el.style.transform = `translate3d(${c.x * sx}px, ${c.y * sy}px, 0)`;
      el.style.width = `${c.w * sx}px`;
      el.style.height = `${c.h * sy}px`;
    });
  }, [controller, plan, W, H, aw, ah, sx, sy]);

  const drag = useRef<{ px: number; py: number; crop: Rect; release: () => void } | null>(null);

  const toSource = (e: ReactPointerEvent<HTMLElement>, host: HTMLElement) => {
    const r = host.getBoundingClientRect();
    return { x: ((e.clientX - r.left) / r.width) * W, y: ((e.clientY - r.top) / r.height) * H };
  };

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const p = toSource(e, e.currentTarget);
    const crop = cropAt(plan, W, H, aw, ah, controller.time);
    const inside = p.x >= crop.x && p.x <= crop.x + crop.w && p.y >= crop.y && p.y <= crop.y + crop.h;
    if (!inside && plan.method !== "manual") {
      controller.toggle();
      return;
    }
    controller.pause();
    let start = crop;
    if (!inside) {
      // manual: jump the frame to the pointer, then keep dragging
      const c = centerForTopLeft(W, H, crop.w, crop.h, p.x - crop.w / 2, p.y - crop.h / 2);
      actions.setCenterAtPlayhead(c.cx, c.cy);
      start = { ...crop, x: clamp(Math.round(p.x - crop.w / 2), 0, W - crop.w), y: clamp(Math.round(p.y - crop.h / 2), 0, H - crop.h) };
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { px: p.x, py: p.y, crop: start, release: store.suspend() };
    ui.setSelectedKeyframe(null);
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const p = toSource(e, e.currentTarget);
    const c = centerForTopLeft(W, H, d.crop.w, d.crop.h, d.crop.x + (p.x - d.px), d.crop.y + (p.y - d.py));
    actions.setCenterAtPlayhead(c.cx, c.cy);
  };

  const end = () => {
    drag.current?.release();
    drag.current = null;
  };

  const label =
    plan.method === "manual"
      ? `Manual · ${plan.keyframes.length} keyframe${plan.keyframes.length === 1 ? "" : "s"}`
      : plan.method === "smart"
        ? `${REFRAME_METHOD_LABELS.smart}${plan.source ? ` · ${plan.source}` : ""}`
        : REFRAME_METHOD_LABELS[plan.method];

  return (
    <div
      className="absolute inset-0 cursor-crosshair touch-none select-none"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={end}
      onPointerCancel={end}
    >
      <div
        ref={boxRef}
        className="absolute top-0 left-0 cursor-grab shadow-[0_0_0_9999px_rgb(0_0_0/0.55)] ring-2 ring-primary active:cursor-grabbing"
      >
        {/* rule of thirds */}
        <div className="pointer-events-none absolute inset-0 opacity-40">
          <div className="absolute inset-y-0 left-1/3 w-px bg-white/50" />
          <div className="absolute inset-y-0 left-2/3 w-px bg-white/50" />
          <div className="absolute inset-x-0 top-1/3 h-px bg-white/50" />
          <div className="absolute inset-x-0 top-2/3 h-px bg-white/50" />
        </div>
        <span className="pointer-events-none absolute -top-px left-0 -translate-y-full rounded-t bg-primary-solid px-1.5 py-0.5 text-[10px] font-semibold whitespace-nowrap text-primary-foreground capitalize">
          {label}
        </span>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ split
type RegionKey = "split_top" | "split_bottom";

function SplitRegions({ rect }: { rect: Rect }) {
  const { source } = useEditor();
  const draft = useDraft();
  const plan = draft.reframe;
  const out = outputSize(draft.export_settings.aspect_ratio, draft.export_settings.resolution);
  const layout = splitLayout(plan, source.width, source.height, out.w, out.h);
  const sx = rect.w / source.width;
  const sy = rect.h / source.height;
  return (
    <div className="absolute inset-0 bg-black/45">
      <RegionBox regionKey="split_top" label="Top" rect={rect} crop={layout.top} sx={sx} sy={sy} tone="violet" />
      <RegionBox regionKey="split_bottom" label="Bottom" rect={rect} crop={layout.bottom} sx={sx} sy={sy} tone="sky" />
    </div>
  );
}

function RegionBox({
  regionKey,
  label,
  rect,
  crop,
  sx,
  sy,
  tone,
}: {
  regionKey: RegionKey;
  label: string;
  rect: Rect;
  crop: Rect;
  sx: number;
  sy: number;
  tone: "violet" | "sky";
}) {
  const { store } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const region = draft.reframe[regionKey] ?? { x: 0, y: 0, w: 0.5, h: 1 };
  const drag = useRef<{ mode: "move" | "resize"; x: number; y: number; region: SplitRegion; release: () => void } | null>(
    null,
  );

  const begin = (mode: "move" | "resize", e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { mode, x: e.clientX, y: e.clientY, region, release: store.suspend() };
  };
  const move = (e: ReactPointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = (e.clientX - d.x) / rect.w;
    const dy = (e.clientY - d.y) / rect.h;
    const r = d.region;
    const round = (v: number) => Math.round(v * 10000) / 10000;
    let next: SplitRegion;
    if (d.mode === "move") {
      next = { ...r, x: round(clamp(r.x + dx, 0, 1 - r.w)), y: round(clamp(r.y + dy, 0, 1 - r.h)) };
    } else {
      next = { ...r, w: round(clamp(r.w + dx, 0.05, 1 - r.x)), h: round(clamp(r.h + dy, 0.05, 1 - r.y)) };
    }
    actions.patchReframe({ [regionKey]: next });
  };
  const end = () => {
    drag.current?.release();
    drag.current = null;
  };

  const color = tone === "violet" ? "ring-primary bg-primary" : "ring-sky-400 bg-sky-400";
  return (
    <>
      {/* effective crop (panel aspect, centered in the region) */}
      <div
        className={cn("pointer-events-none absolute border border-dashed", tone === "violet" ? "border-primary/70" : "border-sky-400/70")}
        style={{ left: crop.x * sx, top: crop.y * sy, width: crop.w * sx, height: crop.h * sy }}
      />
      <div
        role="group"
        aria-label={`${label} panel region`}
        className={cn("absolute cursor-move touch-none ring-2 select-none", color.split(" ")[0], "bg-transparent")}
        style={{ left: region.x * rect.w, top: region.y * rect.h, width: region.w * rect.w, height: region.h * rect.h }}
        onPointerDown={(e) => begin("move", e)}
        onPointerMove={move}
        onPointerUp={end}
        onPointerCancel={end}
      >
        <span
          className={cn(
            "pointer-events-none absolute top-0 left-0 rounded-br px-1.5 py-0.5 text-[10px] font-semibold text-white",
            color.split(" ")[1],
          )}
        >
          {label}
        </span>
        <span
          aria-label={`Resize ${label.toLowerCase()} region`}
          className={cn(
            "absolute -right-1.5 -bottom-1.5 size-3 cursor-nwse-resize rounded-sm ring-2 ring-black/60",
            color.split(" ")[1],
          )}
          onPointerDown={(e) => begin("resize", e)}
          onPointerMove={move}
          onPointerUp={end}
          onPointerCancel={end}
        />
      </div>
    </>
  );
}
