"use client";

import { useEffect, useId, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import type { SplitRegion } from "@/lib/api/types";
import {
  aspectRatio,
  centerForTopLeft,
  coverRect,
  cropAt,
  cropToCss,
  fitBlurSigma,
  fitRect,
  moveRegion,
  outputSize,
  splitLayout,
  type Rect,
} from "@/lib/geometry";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { SafeZones } from "./safe-zones";
import { SubtitleOverlay } from "./subtitle-overlay";
import { VideoMirror } from "./video-mirror";

const FULL = (W: number, H: number): Rect => ({ x: 0, y: 0, w: W, h: H });

function applyVideoBox(el: HTMLVideoElement, box: Rect): void {
  el.style.width = `${box.w}px`;
  el.style.height = `${box.h}px`;
  el.style.transform = `translate3d(${box.x}px, ${box.y}px, 0)`;
}

/**
 * Live vertical preview: a muted <video> on the source synced to the master player, framed with CSS transforms
 * computed by lib/geometry (the same numbers FFmpeg uses). FIT = blurred cover background + contained video;
 * SPLIT = top panel (video) + bottom panel (canvas mirror of the same video).
 */
export function LivePreview({ frameW, frameH }: { frameW: number; frameH: number }) {
  const { controller, source, fonts, ui, store } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const plan = draft.reframe;
  const W = source.width;
  const H = source.height;
  const [aw, ah] = aspectRatio(draft.export_settings.aspect_ratio);
  const out = outputSize(draft.export_settings.aspect_ratio, draft.export_settings.resolution);
  const clipStart = draft.start;

  useEffect(() => {
    if (!video) return;
    return controller.addFollower({ el: video, offset: () => 0 });
  }, [video, controller]);

  const layout = useMemo(() => {
    if (plan.method === "split") {
      const l = splitLayout(plan, W, H, out.w, out.h);
      const topH = (l.topH / out.h) * frameH;
      return {
        kind: "split" as const,
        viewport: { x: 0, y: 0, w: frameW, h: topH },
        crop: l.top,
        bottom: { box: { x: 0, y: topH, w: frameW, h: frameH - topH }, crop: l.bottom },
      };
    }
    if (plan.method === "fit") {
      return { kind: "fit" as const, viewport: fitRect(W, H, frameW, frameH), crop: FULL(W, H), bottom: null };
    }
    return { kind: "crop" as const, viewport: { x: 0, y: 0, w: frameW, h: frameH }, crop: null, bottom: null };
  }, [plan, W, H, out.w, out.h, frameW, frameH]);

  // per-frame framing for crop methods; static for fit/split
  useEffect(() => {
    if (!video) return;
    const vp = layout.viewport;
    if (layout.crop) {
      applyVideoBox(video, cropToCss(layout.crop, W, H, vp.w, vp.h));
      return;
    }
    return controller.onFrame((time) => {
      applyVideoBox(video, cropToCss(cropAt(plan, W, H, aw, ah, time - clipStart), W, H, vp.w, vp.h));
    });
  }, [video, layout, controller, plan, W, H, aw, ah, clipStart]);

  // ---------------------------------------------------------------- drag to reframe (manual / split regions)
  const drag = useRef<{
    kind: "crop" | "top" | "bottom";
    x: number;
    y: number;
    crop: Rect;
    region: SplitRegion | null;
    release: () => void;
  } | null>(null);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || layout.kind === "fit") return;
    const rect = e.currentTarget.getBoundingClientRect();
    const py = e.clientY - rect.top;
    controller.pause();
    let kind: "crop" | "top" | "bottom" = "crop";
    let crop: Rect;
    let region: SplitRegion | null = null;
    if (layout.kind === "split") {
      kind = py < layout.viewport.h ? "top" : "bottom";
      crop = kind === "top" ? layout.crop : layout.bottom.crop;
      region = (kind === "top" ? plan.split_top : plan.split_bottom) ?? null;
      if (!region) return;
    } else {
      crop = cropAt(plan, W, H, aw, ah, controller.time - clipStart);
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { kind, x: e.clientX, y: e.clientY, crop, region, release: store.suspend() };
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const panelH = d.kind === "bottom" && layout.bottom ? layout.bottom.box.h : layout.viewport.h;
    // content follows the pointer: the crop window moves the opposite way
    const dxSrc = ((e.clientX - d.x) * d.crop.w) / frameW;
    const dySrc = ((e.clientY - d.y) * d.crop.h) / panelH;
    if (d.kind === "crop") {
      const c = centerForTopLeft(W, H, d.crop.w, d.crop.h, d.crop.x - dxSrc, d.crop.y - dySrc);
      actions.setCenterAtPlayhead(c.cx, c.cy);
    } else if (d.region) {
      const r = d.region;
      const next = moveRegion(r, r.x + r.w / 2 - dxSrc / W, r.y + r.h / 2 - dySrc / H);
      actions.patchReframe(d.kind === "top" ? { split_top: next } : { split_bottom: next });
    }
  };

  const endDrag = () => {
    drag.current?.release();
    drag.current = null;
  };

  const sigma = fitBlurSigma(plan.background_blur, frameW);
  const fitEqId = `fit-eq-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const cover = coverRect(W, H, frameW, frameH);
  const canDrag = layout.kind !== "fit";

  return (
    <div
      className={cn(
        "absolute inset-0 overflow-hidden bg-black select-none",
        // touch drags reframe: without touch-action none the browser starts a page pan and cancels the drag
        canDrag && "cursor-grab touch-none active:cursor-grabbing",
      )}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      title={canDrag ? (layout.kind === "split" ? "Drag a panel to reposition its region" : "Drag to reframe (switches to Manual)") : undefined}
    >
      {layout.kind === "fit" ? (
        <FitEqFilter id={fitEqId} />
      ) : null}
      {layout.kind === "fit" ? (
        <VideoMirror
          video={video}
          crop={FULL(W, H)}
          width={cover.w}
          height={cover.h}
          resolution={0.25}
          className="absolute"
          style={{
            left: cover.x,
            top: cover.y,
            filter: `${sigma > 0 ? `blur(${sigma}px) ` : ""}url(#${fitEqId})`,
            transform: sigma > 0 ? `scale(${1 + (4 * sigma) / Math.min(cover.w, cover.h)})` : undefined,
          }}
        />
      ) : null}
      <div
        className="absolute overflow-hidden"
        style={{
          left: layout.viewport.x,
          top: layout.viewport.y,
          width: layout.viewport.w,
          height: layout.viewport.h,
        }}
      >
        <video
          ref={setVideo}
          src={source.url}
          muted
          playsInline
          preload="auto"
          disablePictureInPicture
          className="absolute top-0 left-0 max-w-none origin-top-left object-fill"
          aria-label="Live vertical preview"
        />
      </div>
      {layout.kind === "split" && layout.bottom ? (
        <VideoMirror
          video={video}
          crop={layout.bottom.crop}
          width={layout.bottom.box.w}
          height={layout.bottom.box.h}
          className="absolute left-0"
          style={{ top: layout.bottom.box.y }}
        />
      ) : null}
      {layout.kind === "split" ? (
        <div className="pointer-events-none absolute inset-x-0 h-px bg-white/25" style={{ top: layout.viewport.h }} />
      ) : null}
      {draft.subtitles_enabled ? (
        <SubtitleOverlay
          controller={controller}
          style={draft.subtitle_style}
          track={draft.subtitle_track}
          clipStart={clipStart}
          outW={out.w}
          outH={out.h}
          frameW={frameW}
          frameH={frameH}
          fonts={fonts}
        />
      ) : null}
      {ui.showSafeZones ? <SafeZones /> : null}
    </div>
  );
}


/**
 * FFmpeg's FIT background uses `eq=brightness=-0.08:saturation=1.1` after the blur: an *additive* offset
 * (≈ −20/255 on every channel), not CSS `brightness()` (multiplicative). Same chain as an SVG filter.
 */
function FitEqFilter({ id }: { id: string }) {
  return (
    <svg width="0" height="0" className="absolute" aria-hidden focusable="false">
      <filter id={id} colorInterpolationFilters="sRGB">
        <feComponentTransfer>
          <feFuncR type="linear" slope="1" intercept="-0.08" />
          <feFuncG type="linear" slope="1" intercept="-0.08" />
          <feFuncB type="linear" slope="1" intercept="-0.08" />
        </feComponentTransfer>
        <feColorMatrix type="saturate" values="1.1" />
      </filter>
    </svg>
  );
}
