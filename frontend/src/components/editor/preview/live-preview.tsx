"use client";

import { useEffect, useId, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react";

import { mediaUrl } from "@/lib/api/client";
import type { SplitRegion, SubtitleStyle } from "@/lib/api/types";
import {
  aspectRatio,
  centerForTopLeft,
  coverRect,
  cropAt,
  cropToCss,
  fitBlurSigma,
  fillerPanels,
  fitRect,
  moveRegion,
  outputSize,
  splitLayout,
  type Rect,
} from "@/lib/geometry";
import { cn } from "@/lib/utils";
import { zoomAt, zoomCssTransform } from "@/lib/zoom";

import { useDraft, useEditor } from "../editor-context";
import { usePlayerSelector } from "../player-controller";
import { useEditorActions } from "../use-editor-actions";
import { MotionLayer } from "./motion-layer";
import { OverlayLayer } from "./overlay-layer";
import { SafeZones } from "./safe-zones";
import { SubtitleOverlay } from "./subtitle-overlay";
import { BLUR_MAX_PX, GLITCH_SHIFT_PX, glitchJitter, punchesOf, transitionCuts, transitionFxAt } from "./transitions";
import { VideoMirror } from "./video-mirror";
import { WatermarkLayer } from "./watermark-layer";

const FULL = (W: number, H: number): Rect => ({ x: 0, y: 0, w: W, h: H });

function applyVideoBox(el: HTMLVideoElement, box: Rect): void {
  el.style.width = `${box.w}px`;
  el.style.height = `${box.h}px`;
  el.style.transform = `translate3d(${box.x}px, ${box.y}px, 0)`;
}

/**
 * Live vertical preview of the OUTPUT timeline. Two muted "deck" <video> elements on the source alternate at the
 * cuts (the player pre-rolls the next segment on the hidden deck), framed with CSS transforms from lib/geometry
 * (the same numbers FFmpeg uses); the reframed frame is then zoomed with lib/zoom (§16.3), transitions are
 * approximated with CSS (§16.4) and subtitles + text overlays are drawn on top (never zoomed).
 * FIT = blurred cover background + contained video; SPLIT = top panel (video) + bottom panel (canvas mirror).
 * Split-screen FILLER: everything above happens inside the clip panel; a muted looping <video> follows the clock in
 * the other panel and the captions sit on the seam (the renderer stacks the filler before burning subtitles).
 * The motion graphics layer (HyperFrames template in an iframe) goes over captions and texts, under the watermark.
 */
export function LivePreview({ frameW, frameH }: { frameW: number; frameH: number }) {
  const { controller, source, fonts, ui, store } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const [deck0, setDeck0] = useState<HTMLVideoElement | null>(null);
  const [deck1, setDeck1] = useState<HTMLVideoElement | null>(null);
  const activeIndex = usePlayerSelector(controller, (c) => c.active);
  const video = activeIndex === 0 ? (deck0 ?? deck1) : (deck1 ?? deck0);
  const plan = draft.reframe;
  const W = source.width;
  const H = source.height;
  const [aw, ah] = aspectRatio(draft.export_settings.aspect_ratio);
  const out = outputSize(draft.export_settings.aspect_ratio, draft.export_settings.resolution);
  // split-screen filler: the clip owns one panel of the frame (frame px: panelY, panelH; output px: outMainH)
  const filler = draft.filler;
  const fp = filler ? fillerPanels(out.h, filler.ratio, filler.position) : null;
  const panelH = fp ? (fp.mainH / out.h) * frameH : frameH;
  const panelY = fp ? (fp.mainY / out.h) * frameH : 0;
  const outMainH = fp ? fp.mainH : out.h;
  // aspect of the crop window: the clip panel when a filler takes part of the frame
  const [caw, cah] = fp ? [out.w, outMainH] : [aw, ah];
  const zoomLayer = useRef<HTMLDivElement>(null);
  const blackRef = useRef<HTMLDivElement>(null);
  const whiteRef = useRef<HTMLDivElement>(null);
  const glitchId = `glitch-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const glitchR = useRef<SVGFEOffsetElement>(null);
  const glitchB = useRef<SVGFEOffsetElement>(null);

  useEffect(() => {
    controller.attachDeck(0, deck0);
    return () => controller.attachDeck(0, null);
  }, [deck0, controller]);
  useEffect(() => {
    controller.attachDeck(1, deck1);
    return () => controller.attachDeck(1, null);
  }, [deck1, controller]);

  const layout = useMemo(() => {
    if (plan.method === "split") {
      const l = splitLayout(plan, W, H, out.w, outMainH);
      const topH = (l.topH / outMainH) * panelH;
      return {
        kind: "split" as const,
        viewport: { x: 0, y: 0, w: frameW, h: topH },
        crop: l.top,
        bottom: { box: { x: 0, y: topH, w: frameW, h: panelH - topH }, crop: l.bottom },
      };
    }
    if (plan.method === "fit") {
      return { kind: "fit" as const, viewport: fitRect(W, H, frameW, panelH), crop: FULL(W, H), bottom: null };
    }
    return { kind: "crop" as const, viewport: { x: 0, y: 0, w: frameW, h: panelH }, crop: null, bottom: null };
  }, [plan, W, H, out.w, outMainH, frameW, panelH]);

  const cuts = useMemo(() => transitionCuts(draft.segments), [draft.segments]);
  const punches = useMemo(() => punchesOf(cuts), [cuts]);
  const zooms = draft.zooms;

  // per frame: framing of both decks, active deck visibility, zoom window, transition effects
  useEffect(() => {
    const decks = [deck0, deck1];
    const vp = layout.viewport;
    const kOut = out.w / 1080;
    return controller.onFrame((time) => {
      const box = layout.crop
        ? cropToCss(layout.crop, W, H, vp.w, vp.h)
        : cropToCss(cropAt(plan, W, H, caw, cah, time), W, H, vp.w, vp.h);
      decks.forEach((d, i) => {
        if (!d) return;
        applyVideoBox(d, box);
        d.style.visibility = i === controller.active || !decks[controller.active] ? "visible" : "hidden";
      });
      const fx = transitionFxAt(cuts, time);
      const z = zoomAt(zooms, time, punches);
      const layer = zoomLayer.current;
      if (layer) {
        layer.style.transform = zoomCssTransform(frameW, panelH, z);
        const filters: string[] = [];
        if (fx.blur > 0) filters.push(`blur(${(BLUR_MAX_PX * kOut * fx.blur * frameW) / out.w}px)`);
        if (fx.glitch > 0) filters.push(`url(#${glitchId})`);
        layer.style.filter = filters.join(" ");
        layer.style.translate = fx.glitch > 0 ? `${glitchJitter(time) * 0.012 * frameW}px 0` : "";
      }
      if (fx.glitch > 0) {
        const shift = (GLITCH_SHIFT_PX * frameW) / 1080;
        glitchR.current?.setAttribute("dx", String(shift));
        glitchB.current?.setAttribute("dx", String(-shift));
      }
      if (blackRef.current) blackRef.current.style.opacity = String(fx.black);
      if (whiteRef.current) whiteRef.current.style.opacity = String(fx.white);
      controller.setTransitionGain(fx.gain);
    });
  }, [deck0, deck1, layout, controller, plan, W, H, caw, cah, cuts, punches, zooms, frameW, panelH, out.w, glitchId]);

  // ---------------------------------------------------------------- split-screen filler (follows the clock, loops)
  const [fillerEl, setFillerEl] = useState<HTMLVideoElement | null>(null);
  const fillerOffset = filler?.offset ?? 0;
  useEffect(() => {
    if (!fillerEl) return;
    // re-attached when "starts at" changes: attaching syncs the follower at once, also while paused
    return controller.addFollower({ el: fillerEl, offset: () => -fillerOffset, wrap: true });
  }, [fillerEl, controller, fillerOffset]);
  const fillerSrc = filler ? mediaUrl(`/api/media/fillers/${filler.kind}/${encodeURIComponent(filler.ref)}`) : null;
  const seam = fp?.seam ?? null;
  const subtitleStyle = useMemo<SubtitleStyle>(
    () =>
      seam === null
        ? draft.subtitle_style
        : { ...draft.subtitle_style, position_y: Math.round(Math.min(Math.max(seam, 0.05), 0.95) * 1e4) / 1e4 },
    [draft.subtitle_style, seam],
  );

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
    const py = e.clientY - rect.top - panelY;
    if (py < 0 || py > panelH) return; // the filler panel is not draggable
    controller.pause();
    ui.setSelection(null);
    let kind: "crop" | "top" | "bottom" = "crop";
    let crop: Rect;
    let region: SplitRegion | null = null;
    if (layout.kind === "split") {
      kind = py < layout.viewport.h ? "top" : "bottom";
      crop = kind === "top" ? layout.crop : layout.bottom.crop;
      region = (kind === "top" ? plan.split_top : plan.split_bottom) ?? null;
      if (!region) return;
    } else {
      crop = cropAt(plan, W, H, caw, cah, controller.time);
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
  const cover = coverRect(W, H, frameW, panelH);
  const canDrag = layout.kind !== "fit";
  const deckClass = "absolute top-0 left-0 max-w-none origin-top-left object-fill";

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
      data-live-preview=""
    >
      <GlitchFilter id={glitchId} rRef={glitchR} bRef={glitchB} />
      {layout.kind === "fit" ? <FitEqFilter id={fitEqId} /> : null}
      {/* clip panel (the whole frame without a filler): reframed frame zoomed as a whole (§16.3) + transitions */}
      <div className="absolute inset-x-0 overflow-hidden" style={{ top: panelY, height: panelH }} data-clip-panel="">
        <div ref={zoomLayer} className="absolute inset-0 origin-top-left" data-zoom-layer="">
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
            style={{ left: layout.viewport.x, top: layout.viewport.y, width: layout.viewport.w, height: layout.viewport.h }}
          >
            <video
              ref={setDeck0}
              src={source.url}
              muted
              playsInline
              preload="auto"
              disablePictureInPicture
              className={deckClass}
              aria-label="Live vertical preview"
              data-deck="0"
            />
            <video
              ref={setDeck1}
              src={source.url}
              muted
              playsInline
              preload="auto"
              disablePictureInPicture
              className={deckClass}
              aria-hidden
              data-deck="1"
              style={{ visibility: "hidden" }}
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
        </div>
        {/* transitions */}
        <div ref={blackRef} className="pointer-events-none absolute inset-0 bg-black opacity-0" aria-hidden />
        <div ref={whiteRef} className="pointer-events-none absolute inset-0 bg-white opacity-0" aria-hidden />
      </div>
      {fp && fillerSrc ? (
        <>
          <video
            key={fillerSrc}
            ref={setFillerEl}
            src={fillerSrc}
            muted
            loop
            playsInline
            preload="auto"
            disablePictureInPicture
            aria-label="Split-screen filler video"
            data-filler=""
            className="pointer-events-none absolute inset-x-0 w-full bg-black object-cover"
            style={{ top: (fp.fillerY / out.h) * frameH, height: frameH - panelH }}
          />
          <div
            className="pointer-events-none absolute inset-x-0 h-px bg-white/25"
            style={{ top: fp.mainY === 0 ? panelH : panelY }}
            aria-hidden
          />
        </>
      ) : null}
      {draft.subtitles_enabled ? (
        <SubtitleOverlay
          controller={controller}
          style={subtitleStyle}
          track={draft.subtitle_track}
          clipStart={0}
          outW={out.w}
          outH={out.h}
          frameW={frameW}
          frameH={frameH}
          fonts={fonts}
        />
      ) : null}
      <OverlayLayer frameW={frameW} frameH={frameH} outW={out.w} outH={out.h} />
      <MotionLayer frameW={frameW} outW={out.w} outH={out.h} />
      <WatermarkLayer frameW={frameW} frameH={frameH} />
      {ui.showSafeZones ? <SafeZones /> : null}
    </div>
  );
}

/** RGB split for the glitch transition: red shifted right, blue left, green kept. */
function GlitchFilter({
  id,
  rRef,
  bRef,
}: {
  id: string;
  rRef: RefObject<SVGFEOffsetElement | null>;
  bRef: RefObject<SVGFEOffsetElement | null>;
}) {
  return (
    <svg width="0" height="0" className="absolute" aria-hidden focusable="false">
      <filter id={id} colorInterpolationFilters="sRGB" x="-5%" y="0" width="110%" height="100%">
        <feColorMatrix in="SourceGraphic" type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="r" />
        <feOffset ref={rRef} in="r" dx="8" dy="0" result="r2" />
        <feColorMatrix in="SourceGraphic" type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="g" />
        <feColorMatrix in="SourceGraphic" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="b" />
        <feOffset ref={bRef} in="b" dx="-8" dy="0" result="b2" />
        <feBlend in="r2" in2="g" mode="screen" result="rg" />
        <feBlend in="rg" in2="b2" mode="screen" />
      </filter>
    </svg>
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
