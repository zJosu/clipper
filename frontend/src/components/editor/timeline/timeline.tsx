"use client";

import {
  Captions,
  Film,
  Magnet,
  Maximize2,
  Minus,
  Plus,
  Redo2,
  Scissors,
  SquarePlus,
  Trash2,
  Type,
  Undo2,
  WholeWord,
  ZoomIn,
} from "lucide-react";
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";

import { Button } from "@/components/ui/button";
import { Toggle } from "@/components/ui/toggle";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { Word } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { segmentOffsets, totalDuration } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { useDraft, useDraftState, useEditor } from "../editor-context";
import { rulerStep } from "../editor-utils";
import { useEditorActions } from "../use-editor-actions";
import { isTypingTarget } from "../use-editor-shortcuts";
import { CuesTrack, TextTrack, WordsLane, ZoomTrack } from "./item-tracks";
import type { TimelineCtx } from "./timeline-ctx";
import { clampView, fitView, mapSourcePoints, mapSourceSpans, nearestSnap, viewDomain, type View } from "./timeline-utils";
import { TransportBar } from "./transport-bar";
import { VideoTrack } from "./video-track";

const SNAP_PX = 8;
const RULER_H = 22;
const VIDEO_H = 58;
const TEXT_H = 26;
const ZOOM_H = 22;
const CUES_H = 26;
const WORDS_H = 18;

interface FlatWord {
  start: number;
  end: number;
  text: string;
}

/** Bottom panel: transport + edit tools + zoomable multi-track timeline of the OUTPUT (composition). */
export function TimelinePanel({ onOpenShortcuts }: { onOpenShortcuts: () => void }) {
  const { controller, source, transcript, scenes, store, ui } = useEditor();
  const draft = useDraft();
  const { canUndo, canRedo } = useDraftState();
  const actions = useEditorActions();
  const segs = draft.segments;
  const total = totalDuration(segs);

  const trackRef = useRef<HTMLDivElement>(null);
  const tracksId = useId();
  const [width, setWidth] = useState(0);
  const [viewState, setView] = useState<View | null>(null);
  const [snapping, setSnapping] = useState(true);
  const [snapLine, setSnapLine] = useState<number | null>(null);
  const totalRef = useRef(total);
  useEffect(() => {
    totalRef.current = total;
  });

  useLayoutEffect(() => {
    const el = trackRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.floor(entry.contentRect.width);
      if (w <= 0) return;
      setWidth(w);
      setView((prev) => (prev ? clampView(prev, w, totalRef.current) : fitView(w, totalRef.current)));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // the view stays valid when the clip gets shorter / longer (clamped on every render)
  const view = width > 0 ? clampView(viewState ?? fitView(width, total), width, total) : { start: 0, pps: 1 };
  const viewEnd = view.start + (width > 0 ? width / view.pps : 0);
  const xOf = useCallback((t: number) => (t - view.start) * view.pps, [view.start, view.pps]);

  const zoomAt = useCallback(
    (factor: number, anchorX?: number) => {
      setView((prev) => {
        if (!prev || width <= 0) return prev;
        const ax = anchorX ?? Math.min(width, Math.max(0, (controller.time - prev.start) * prev.pps));
        const tAnchor = prev.start + ax / prev.pps;
        const pps = prev.pps * factor;
        return clampView({ pps, start: tAnchor - ax / pps }, width, totalRef.current);
      });
    },
    [width, controller],
  );
  const pan = useCallback(
    (seconds: number) => setView((prev) => (prev ? clampView({ ...prev, start: prev.start + seconds }, width, totalRef.current) : prev)),
    [width],
  );
  const fitAll = useCallback(() => {
    if (width > 0) setView(fitView(width, totalRef.current));
  }, [width]);

  // wheel: ctrl/cmd → zoom at pointer; otherwise horizontal pan
  const lanesRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = lanesRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const track = trackRef.current;
      if (!track) return;
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        zoomAt(Math.exp(-e.deltaY * 0.0025), e.clientX - track.getBoundingClientRect().left);
        return;
      }
      const horizontal = Math.abs(e.deltaX) > Math.abs(e.deltaY);
      // a plain vertical wheel pans only when the page itself cannot scroll; Shift+wheel always pans
      const page = document.scrollingElement;
      const pageScrolls = page ? page.scrollHeight > page.clientHeight + 1 : false;
      if (!e.shiftKey && !horizontal && pageScrolls) return;
      const dx = e.shiftKey ? e.deltaY || e.deltaX : horizontal ? e.deltaX : e.deltaY;
      if (!dx) return;
      e.preventDefault();
      setView((prev) => (prev ? clampView({ ...prev, start: prev.start + dx / prev.pps }, width, totalRef.current) : prev));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt, width]);

  // = / - keyboard zoom
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      if (e.key === "=" || e.key === "+") {
        e.preventDefault();
        zoomAt(1.5);
      } else if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        zoomAt(1 / 1.5);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoomAt]);

  // keep the playhead visible while playing
  useEffect(() => {
    return controller.onFrame((t) => {
      if (!controller.playing || width <= 0) return;
      setView((prev) => {
        if (!prev) return prev;
        const end = prev.start + width / prev.pps;
        if (t > end - 24 / prev.pps || t < prev.start) {
          return clampView({ ...prev, start: t - (width * 0.1) / prev.pps }, width, totalRef.current);
        }
        return prev;
      });
    });
  }, [controller, width]);

  // ------------------------------------------------------------------ source data → output time
  const words = useMemo<FlatWord[]>(() => {
    const out: FlatWord[] = [];
    for (const seg of transcript?.segments ?? []) {
      for (const w of seg.words as Word[]) {
        const text = w.text.trim();
        if (text) out.push({ start: w.start, end: Math.max(w.end, w.start), text });
      }
    }
    return out.sort((a, b) => a.start - b.start);
  }, [transcript]);
  const wordStarts = useMemo(() => words.map((w) => w.start), [words]);
  const wordEdgesSrc = useMemo(() => [...new Set(words.flatMap((w) => [w.start, w.end]))].sort((a, b) => a - b), [words]);
  const cutsSrc = useMemo(() => (scenes?.scenes ?? []).filter((s) => s.index > 0 && s.start > 0).map((s) => s.start).sort((a, b) => a - b), [scenes]);
  const srcCandidates = useMemo(() => [...new Set([...wordEdgesSrc, ...cutsSrc])].sort((a, b) => a - b), [wordEdgesSrc, cutsSrc]);

  const mappedWords = useMemo(() => mapSourceSpans(words, wordStarts, segs), [words, wordStarts, segs]);
  const outCandidates = useMemo(() => {
    const pts = mapSourcePoints(srcCandidates, segs);
    const bounds = [...segmentOffsets(segs), totalDuration(segs)];
    return [...new Set([...pts, ...bounds])].sort((a, b) => a - b);
  }, [srcCandidates, segs]);
  const mappedCuts = useMemo(() => mapSourcePoints(cutsSrc, segs), [cutsSrc, segs]);
  const itemEdges = useMemo(() => {
    const out: number[] = [];
    for (const o of draft.overlays) out.push(o.start, o.end);
    for (const z of draft.zooms) out.push(z.start, z.end);
    for (const c of draft.subtitle_track?.cues ?? []) out.push(c.start, c.end);
    return out;
  }, [draft.overlays, draft.zooms, draft.subtitle_track]);

  const ctx: TimelineCtx = {
    view,
    width,
    viewEnd,
    total,
    xOf,
    timeAt: (clientX: number) => {
      const track = trackRef.current;
      if (!track) return 0;
      const x = clientX - track.getBoundingClientRect().left;
      return Math.min(total, Math.max(0, view.start + x / view.pps));
    },
    snapOut: (t, altKey, exclude = []) => {
      if (!snapping || altKey) return null;
      const extra = [controller.time, ...itemEdges.filter((v) => !exclude.some((x) => Math.abs(x - v) < 1e-9))];
      return nearestSnap(t, SNAP_PX / view.pps, [outCandidates], extra);
    },
    snapSrc: (s, altKey) => {
      if (!snapping || altKey) return null;
      return nearestSnap(s, SNAP_PX / view.pps, [srcCandidates], [controller.sourceTime()]);
    },
    setSnapLine,
  };

  // ------------------------------------------------------------------ scrubbing
  const scrubbing = useRef(false);
  const onScrubDown = (e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    scrubbing.current = true;
    controller.pause();
    controller.seek(ctx.timeAt(e.clientX));
  };
  const onScrubMove = (e: ReactPointerEvent<HTMLElement>) => {
    if (scrubbing.current) controller.seek(ctx.timeAt(e.clientX));
  };
  const onScrubUp = () => {
    scrubbing.current = false;
  };
  const scrubHandlers = { onPointerDown: onScrubDown, onPointerMove: onScrubMove, onPointerUp: onScrubUp, onPointerCancel: onScrubUp };

  // ------------------------------------------------------------------ playhead (imperative)
  const playheadRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = playheadRef.current;
    if (!el) return;
    return controller.onFrame((t) => {
      const x = (t - view.start) * view.pps;
      el.style.transform = `translateX(${x}px)`;
      el.style.visibility = x < -1 || x > width + 1 ? "hidden" : "visible";
    });
  }, [controller, view.start, view.pps, width]);

  const selection = ui.selection;
  const canDelete =
    selection !== null && (selection.kind !== "segment" || segs.length > 1) && (selection.kind !== "segment" || segs.some((s) => s.id === selection.id));

  const lanes: Array<{ key: string; h: number; icon: ReactNode; label: string }> = [
    { key: "video", h: VIDEO_H, icon: <Film className="size-3.5" />, label: "Video" },
    { key: "text", h: TEXT_H, icon: <Type className="size-3.5" />, label: "Text" },
    { key: "zoom", h: ZOOM_H, icon: <ZoomIn className="size-3.5" />, label: "Zoom" },
    { key: "cues", h: CUES_H, icon: <Captions className="size-3.5" />, label: "Subtitles" },
    { key: "words", h: WORDS_H, icon: <WholeWord className="size-3.5" />, label: "Words" },
  ];
  const lanesH = RULER_H + lanes.reduce((s, l) => s + l.h, 0);
  let top = RULER_H;
  const laneTop: Record<string, number> = {};
  for (const l of lanes) {
    laneTop[l.key] = top;
    top += l.h;
  }

  return (
    <section aria-label="Timeline" className="flex shrink-0 flex-col border-t border-border bg-surface">
      <TransportBar
        onOpenShortcuts={onOpenShortcuts}
        editTools={
          <div className="flex items-center gap-0.5" role="toolbar" aria-label="Edit tools">
            <ToolButton label="Undo" shortcut="⌘Z" onClick={() => store.undo()} disabled={!canUndo}>
              <Undo2 aria-hidden />
            </ToolButton>
            <ToolButton label="Redo" shortcut="⇧⌘Z" onClick={() => store.redo()} disabled={!canRedo}>
              <Redo2 aria-hidden />
            </ToolButton>
            <span className="mx-1 h-4 w-px bg-border" aria-hidden />
            <ToolButton label="Split at playhead" shortcut="S" onClick={() => actions.splitAtPlayhead()}>
              <Scissors aria-hidden />
            </ToolButton>
            <ToolButton label="Delete selection" shortcut="Del" onClick={() => actions.deleteSelection()} disabled={!canDelete}>
              <Trash2 aria-hidden />
            </ToolButton>
            <ToolButton label="Add fragment from the source" shortcut="F" onClick={() => ui.setFragmentOpen(true)}>
              <SquarePlus aria-hidden />
            </ToolButton>
          </div>
        }
        zoomControls={
          <div className="flex items-center gap-0.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Toggle size="sm" pressed={snapping} onPressedChange={setSnapping} aria-label="Snapping" className="size-7 min-w-7 px-0">
                  <Magnet aria-hidden />
                </Toggle>
              </TooltipTrigger>
              <TooltipContent>Snap to words, scene cuts and edges (hold Alt to bypass)</TooltipContent>
            </Tooltip>
            <ToolButton label="Zoom out" shortcut="−" onClick={() => zoomAt(1 / 1.5)}>
              <Minus aria-hidden />
            </ToolButton>
            <ToolButton label="Zoom in" shortcut="=" onClick={() => zoomAt(1.5)}>
              <Plus aria-hidden />
            </ToolButton>
            <ToolButton label="Fit the clip" onClick={fitAll}>
              <Maximize2 aria-hidden />
            </ToolButton>
          </div>
        }
      />

      <div ref={lanesRef} className="flex select-none" style={{ height: lanesH }}>
        {/* lane labels */}
        <div className="flex w-[4.5rem] shrink-0 flex-col border-r border-border text-muted-foreground" aria-hidden>
          <div style={{ height: RULER_H }} className="border-b border-border" />
          {lanes.map((l) => (
            <div key={l.key} style={{ height: l.h }} className="flex items-center gap-1.5 border-b border-border px-2 text-[10px] last:border-b-0">
              {l.icon}
              <span className="truncate">{l.label}</span>
            </div>
          ))}
        </div>

        <div ref={trackRef} id={tracksId} className="relative min-w-0 flex-1 overflow-hidden">
          {width > 0 ? (
            <>
              {/* ruler */}
              <div className="absolute inset-x-0 top-0 cursor-ew-resize touch-none border-b border-border bg-surface-2/40" style={{ height: RULER_H }} {...scrubHandlers}>
                <Ruler viewStart={view.start} pps={view.pps} width={width} total={total} />
              </div>

              <Lane top={laneTop.video} h={VIDEO_H} scrub={scrubHandlers}>
                {/* source scene cuts inside the clip */}
                {mappedCuts.map((t) =>
                  t >= view.start && t <= viewEnd ? (
                    <div
                      key={`cut-${t}`}
                      title={`Scene cut · ${formatTimestamp(t, { decimals: 2 })}`}
                      className="pointer-events-none absolute inset-y-0 z-10 w-px bg-amber-300/40"
                      style={{ left: xOf(t) }}
                    />
                  ) : null,
                )}
                <VideoTrack ctx={ctx} height={VIDEO_H} />
              </Lane>
              <Lane top={laneTop.text} h={TEXT_H} scrub={scrubHandlers}>
                <TextTrack ctx={ctx} />
              </Lane>
              <Lane top={laneTop.zoom} h={ZOOM_H} scrub={scrubHandlers}>
                <ZoomTrack ctx={ctx} />
              </Lane>
              <Lane top={laneTop.cues} h={CUES_H} scrub={scrubHandlers}>
                <CuesTrack ctx={ctx} />
              </Lane>
              <Lane top={laneTop.words} h={WORDS_H} scrub={scrubHandlers} last>
                <WordsLane words={mappedWords} ctx={ctx} onSeek={(t) => controller.seek(t)} />
                {!transcript && source.hasAudio ? (
                  <span className="absolute inset-y-0 left-2 flex items-center text-[10px] text-muted-foreground">No transcript</span>
                ) : null}
              </Lane>

              {/* end of the clip */}
              <div className="pointer-events-none absolute inset-y-0 border-l border-dashed border-white/25" style={{ left: xOf(total) }} />
              <div className="pointer-events-none absolute inset-y-0 right-0 bg-black/30" style={{ left: Math.max(0, xOf(total)) }} />

              {snapLine !== null ? (
                <div className="pointer-events-none absolute inset-y-0 z-30 w-px bg-primary shadow-[0_0_8px_var(--color-primary)]" style={{ left: xOf(snapLine) }} />
              ) : null}

              {/* playhead */}
              <div ref={playheadRef} className="pointer-events-none absolute inset-y-0 left-0 z-40 w-0" data-playhead="">
                <div className="absolute inset-y-0 -left-px w-0.5 bg-white shadow-[0_0_6px_rgb(0_0_0/0.6)]" />
                <div className="absolute top-0 -left-[6px] h-3 w-3 rounded-b-sm bg-white [clip-path:polygon(0_0,100%_0,100%_55%,50%_100%,0_55%)]" />
              </div>
            </>
          ) : null}
        </div>
      </div>

      <Overview
        total={total}
        viewStart={view.start}
        viewEnd={viewEnd}
        offsets={segmentOffsets(segs)}
        onPan={(center) => setView((prev) => (prev ? clampView({ ...prev, start: center - width / prev.pps / 2 }, width, totalRef.current) : prev))}
        onNudge={pan}
        controls={tracksId}
      />
    </section>
  );
}

function Lane({
  top,
  h,
  scrub,
  last,
  children,
}: {
  top: number;
  h: number;
  scrub: Record<string, (e: ReactPointerEvent<HTMLElement>) => void>;
  last?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={cn("absolute inset-x-0 touch-pan-y", !last && "border-b border-border")} style={{ top, height: h }} {...scrub}>
      {children}
    </div>
  );
}

function ToolButton({
  label,
  shortcut,
  onClick,
  disabled,
  children,
}: {
  label: string;
  shortcut?: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        {/* span wrapper keeps the tooltip working on disabled buttons */}
        <span className="inline-flex">
          <Button variant="ghost" size="icon-sm" onClick={onClick} aria-label={label} disabled={disabled}>
            {children}
          </Button>
        </span>
      </TooltipTrigger>
      <TooltipContent>
        {label}
        {shortcut ? <span className="ml-1.5 text-muted-foreground">{shortcut}</span> : null}
      </TooltipContent>
    </Tooltip>
  );
}

const Ruler = memo(function Ruler({ viewStart, pps, width, total }: { viewStart: number; pps: number; width: number; total: number }) {
  const step = rulerStep(pps);
  const minor = step / (step >= 1 && Number.isInteger(step / 5) ? 5 : 2);
  const ticks: Array<{ t: number; major: boolean }> = [];
  const end = Math.min(viewStart + width / pps, viewDomain(total));
  const first = Math.floor(viewStart / minor) * minor;
  for (let t = first; t <= end + minor && ticks.length < 600; t += minor) {
    const rounded = Math.round(t * 1000) / 1000;
    const major = Math.abs(rounded / step - Math.round(rounded / step)) < 1e-6;
    ticks.push({ t: rounded, major });
  }
  return (
    <div className="pointer-events-none absolute inset-0 overflow-hidden" aria-hidden>
      {ticks.map(({ t, major }) => {
        const x = (t - viewStart) * pps;
        return (
          <div key={t} className="absolute bottom-0" style={{ left: x }}>
            <div className={cn("w-px", major ? "h-2.5 bg-white/30" : "h-1.5 bg-white/12")} />
            {major ? (
              <span className="absolute bottom-3 left-1 font-mono text-[10px] whitespace-nowrap text-muted-foreground tabular-nums">
                {formatTimestamp(t, { decimals: step < 1 ? 1 : 0 })}
              </span>
            ) : null}
          </div>
        );
      })}
    </div>
  );
});

/** Whole-clip overview: segment boundaries and the visible window as a draggable box. */
function Overview({
  total,
  viewStart,
  viewEnd,
  offsets,
  onPan,
  onNudge,
  controls,
}: {
  total: number;
  viewStart: number;
  viewEnd: number;
  offsets: number[];
  onPan: (center: number) => void;
  onNudge: (seconds: number) => void;
  controls: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const domain = viewDomain(total);
  const pct = (t: number) => `${(Math.min(domain, Math.max(0, t)) / Math.max(domain, 1e-6)) * 100}%`;
  const toTime = (clientX: number) => {
    const el = ref.current;
    if (!el) return 0;
    const r = el.getBoundingClientRect();
    return ((clientX - r.left) / r.width) * domain;
  };
  return (
    <div className="flex h-5 items-center gap-2 border-t border-border pr-3 pl-[4.5rem]">
      <div
        ref={ref}
        role="scrollbar"
        aria-controls={controls}
        aria-orientation="horizontal"
        aria-valuemin={0}
        aria-valuemax={Math.round(domain)}
        aria-valuenow={Math.round(viewStart)}
        aria-label="Timeline overview"
        tabIndex={0}
        className="relative mx-3 h-2 flex-1 cursor-pointer touch-none rounded-full bg-white/[0.06] outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onPointerDown={(e) => {
          e.currentTarget.setPointerCapture(e.pointerId);
          dragging.current = true;
          onPan(toTime(e.clientX));
        }}
        onPointerMove={(e) => dragging.current && onPan(toTime(e.clientX))}
        onPointerUp={() => (dragging.current = false)}
        onPointerCancel={() => (dragging.current = false)}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft") {
            e.preventDefault();
            onNudge(-(viewEnd - viewStart) / 4);
          } else if (e.key === "ArrowRight") {
            e.preventDefault();
            onNudge((viewEnd - viewStart) / 4);
          }
        }}
      >
        <div className="absolute inset-y-0 left-0 rounded-full bg-primary/60" style={{ width: pct(total) }} />
        {offsets.slice(1).map((o) => (
          <div key={o} className="absolute inset-y-0 w-px bg-black/70" style={{ left: pct(o) }} />
        ))}
        <div
          className="absolute -inset-y-0.5 rounded-full border border-white/50 bg-white/10"
          style={{ left: pct(viewStart), width: `max(6px, calc(${pct(viewEnd)} - ${pct(viewStart)}))` }}
        />
      </div>
    </div>
  );
}
