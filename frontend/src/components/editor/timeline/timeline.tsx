"use client";

import { AudioLines, Captions, Diamond, Magnet, Maximize2, Minus, Plus, Type } from "lucide-react";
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
import type { SubtitleCue, SubtitleTrack, Word } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { lowerBound, MIN_CLIP_S, MIN_CUE_S, retimeCue, rulerStep, snapTime } from "../editor-utils";
import { useEditorActions, type RangeSnapshot } from "../use-editor-actions";
import { isTypingTarget } from "../use-editor-shortcuts";
import { TransportBar } from "./transport-bar";
import { WaveformCanvas } from "./waveform-canvas";

const MAX_PPS = 400;
const SNAP_PX = 8;
const RULER_H = 24;
const CLIP_H = 64;
const WORDS_H = 22;
const CUES_H = 30;
const LANES_H = RULER_H + CLIP_H + WORDS_H + CUES_H;

interface View {
  start: number;
  /** pixels per second */
  pps: number;
}

function clampView(v: View, width: number, duration: number): View {
  const minPps = width > 0 && duration > 0 ? width / duration : 0.01;
  const pps = Math.min(MAX_PPS, Math.max(minPps, v.pps));
  const maxStart = Math.max(0, duration - width / pps);
  return { pps, start: Math.min(maxStart, Math.max(0, v.start)) };
}

function fitClipView(start: number, end: number, width: number, duration: number): View {
  const len = Math.max(MIN_CLIP_S, end - start);
  const margin = Math.max(2, len * 0.2);
  return clampView({ start: start - margin, pps: width / (len + margin * 2) }, width, duration);
}

interface FlatWord {
  start: number;
  end: number;
  text: string;
}

/** Bottom panel: transport controls + zoomable multi-lane timeline. */
export function TimelinePanel({ onOpenShortcuts }: { onOpenShortcuts: () => void }) {
  const { controller, source, transcript, scenes, waveform, store, ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const duration = source.duration;

  const trackRef = useRef<HTMLDivElement>(null);
  const tracksId = useId();
  const [width, setWidth] = useState(0);
  const [viewState, setView] = useState<View | null>(null);
  const [snapping, setSnapping] = useState(true);
  const [snapLine, setSnapLine] = useState<number | null>(null);

  useLayoutEffect(() => {
    const el = trackRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.floor(entry.contentRect.width);
      if (w <= 0) return;
      setWidth(w);
      setView((prev) => {
        if (prev) return clampView(prev, w, duration);
        const d = store.getState().draft;
        return fitClipView(d.start, d.end, w, duration);
      });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [duration, store]);

  const view = viewState ?? { start: 0, pps: 1 };
  const viewEnd = view.start + (width > 0 ? width / view.pps : 0);
  const xOf = useCallback((t: number) => (t - view.start) * view.pps, [view.start, view.pps]);

  const zoomAt = useCallback(
    (factor: number, anchorX?: number) => {
      setView((prev) => {
        if (!prev || width <= 0) return prev;
        const ax = anchorX ?? Math.min(width, Math.max(0, (controller.time - prev.start) * prev.pps));
        const tAnchor = prev.start + ax / prev.pps;
        const pps = prev.pps * factor;
        return clampView({ pps, start: tAnchor - ax / pps }, width, duration);
      });
    },
    [width, duration, controller],
  );
  const pan = useCallback(
    (seconds: number) => setView((prev) => (prev ? clampView({ ...prev, start: prev.start + seconds }, width, duration) : prev)),
    [width, duration],
  );
  const fitClip = useCallback(() => {
    const d = store.getState().draft;
    if (width > 0) setView(fitClipView(d.start, d.end, width, duration));
  }, [store, width, duration]);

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
        const x = e.clientX - track.getBoundingClientRect().left;
        zoomAt(Math.exp(-e.deltaY * 0.0025), x);
        return;
      }
      const horizontal = Math.abs(e.deltaX) > Math.abs(e.deltaY);
      // A plain vertical wheel pans the timeline only when the page itself cannot scroll (fixed xl workspace);
      // on stacked layouts it must keep scrolling the page. Shift+wheel always pans.
      const page = document.scrollingElement;
      const pageScrolls = page ? page.scrollHeight > page.clientHeight + 1 : false;
      if (!e.shiftKey && !horizontal && pageScrolls) return;
      const dx = e.shiftKey ? e.deltaY || e.deltaX : horizontal ? e.deltaX : e.deltaY;
      if (!dx) return;
      e.preventDefault();
      setView((prev) => (prev ? clampView({ ...prev, start: prev.start + dx / prev.pps }, width, duration) : prev));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt, width, duration]);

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
          return clampView({ ...prev, start: t - (width * 0.1) / prev.pps }, width, duration);
        }
        return prev;
      });
    });
  }, [controller, width, duration]);

  // ------------------------------------------------------------------ data in view
  const words = useMemo<FlatWord[]>(() => {
    const out: FlatWord[] = [];
    for (const seg of transcript?.segments ?? []) {
      for (const w of seg.words as Word[]) {
        const text = w.text.trim();
        if (text) out.push({ start: w.start, end: Math.max(w.end, w.start), text });
      }
    }
    out.sort((a, b) => a.start - b.start);
    return out;
  }, [transcript]);
  const wordStarts = useMemo(() => words.map((w) => w.start), [words]);
  const cuts = useMemo(() => (scenes?.scenes ?? []).filter((s) => s.index > 0 && s.start > 0).map((s) => s.start), [scenes]);
  const snapCandidates = useMemo(() => {
    const set = new Set<number>();
    for (const w of words) {
      set.add(w.start);
      set.add(w.end);
    }
    for (const c of cuts) set.add(c);
    return [...set].sort((a, b) => a - b);
  }, [words, cuts]);

  const snap = useCallback(
    (t: number, altKey: boolean, extra: number[] = []): number | null => {
      if (!snapping || altKey) return null;
      const threshold = SNAP_PX / view.pps;
      const fromList = snapTime(t, snapCandidates, threshold);
      let best = fromList;
      for (const x of extra) {
        if (Math.abs(x - t) <= threshold && (best === null || Math.abs(x - t) < Math.abs(best - t))) best = x;
      }
      return best;
    },
    [snapping, snapCandidates, view.pps],
  );

  const visibleWords = useMemo(() => {
    if (width <= 0) return [];
    const i0 = Math.max(0, lowerBound(wordStarts, view.start) - 1);
    const i1 = lowerBound(wordStarts, viewEnd);
    return words.slice(i0, i1).filter((w) => w.end >= view.start);
  }, [words, wordStarts, view.start, viewEnd, width]);
  const visibleCuts = cuts.filter((c) => c >= view.start && c <= viewEnd);

  // ------------------------------------------------------------------ scrubbing
  const scrubbing = useRef(false);
  const timeAt = (clientX: number) => {
    const track = trackRef.current;
    if (!track) return 0;
    const x = clientX - track.getBoundingClientRect().left;
    return Math.min(duration, Math.max(0, view.start + x / view.pps));
  };
  const onScrubDown = (e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    scrubbing.current = true;
    controller.pause();
    controller.seek(timeAt(e.clientX));
  };
  const onScrubMove = (e: ReactPointerEvent<HTMLElement>) => {
    if (scrubbing.current) controller.seek(timeAt(e.clientX));
  };
  const onScrubUp = () => {
    scrubbing.current = false;
  };

  // ------------------------------------------------------------------ clip range drag
  const rangeDrag = useRef<{
    kind: "start" | "end" | "move";
    x0: number;
    start0: number;
    end0: number;
    snap: RangeSnapshot;
    release: () => void;
  } | null>(null);

  const beginRange = (kind: "start" | "end" | "move", e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    controller.pause();
    rangeDrag.current = {
      kind,
      x0: e.clientX,
      start0: draft.start,
      end0: draft.end,
      snap: actions.snapshotRange(),
      release: store.suspend(),
    };
  };
  const moveRange = (e: ReactPointerEvent<HTMLElement>) => {
    const d = rangeDrag.current;
    if (!d) return;
    const dt = (e.clientX - d.x0) / view.pps;
    const playhead = [controller.time];
    if (d.kind === "start") {
      const raw = d.start0 + dt;
      const s = snap(raw, e.altKey, playhead);
      const v = Math.min(d.end0 - MIN_CLIP_S, Math.max(0, s ?? raw));
      setSnapLine(s !== null && Math.abs(v - s) < 1e-9 ? s : null);
      actions.setRange(v, d.end0, d.snap);
    } else if (d.kind === "end") {
      const raw = d.end0 + dt;
      const s = snap(raw, e.altKey, playhead);
      const v = Math.max(d.start0 + MIN_CLIP_S, Math.min(duration, s ?? raw));
      setSnapLine(s !== null && Math.abs(v - s) < 1e-9 ? s : null);
      actions.setRange(d.start0, v, d.snap);
    } else {
      const len = d.end0 - d.start0;
      let s = d.start0 + dt;
      const a = snap(s, e.altKey, playhead);
      const b = snap(s + len, e.altKey, playhead);
      let line: number | null = null;
      if (a !== null && (b === null || Math.abs(a - s) <= Math.abs(b - (s + len)))) {
        s = a;
        line = a;
      } else if (b !== null) {
        s = b - len;
        line = b;
      }
      const v = Math.min(duration - len, Math.max(0, s));
      setSnapLine(line !== null && Math.abs(v - s) < 1e-9 ? line : null);
      actions.setRange(v, v + len, d.snap);
    }
  };
  const endRange = () => {
    rangeDrag.current?.release();
    rangeDrag.current = null;
    setSnapLine(null);
  };

  // ------------------------------------------------------------------ cue retiming
  const track = draft.subtitle_track;
  const clipDur = draft.end - draft.start;
  const cueDrag = useRef<{
    id: number;
    edge: "start" | "end";
    x0: number;
    cue: SubtitleCue;
    lo: number;
    hi: number;
    release: () => void;
  } | null>(null);

  const beginCue = (cue: SubtitleCue, edge: "start" | "end", e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0 || !track) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    controller.pause();
    const sorted = [...track.cues].sort((a, b) => a.start - b.start);
    const i = sorted.findIndex((c) => c.id === cue.id);
    const prev = sorted[i - 1];
    const next = sorted[i + 1];
    cueDrag.current = {
      id: cue.id,
      edge,
      x0: e.clientX,
      cue,
      lo: edge === "start" ? Math.max(0, prev ? prev.end : 0) : cue.start + MIN_CUE_S,
      hi: edge === "start" ? cue.end - MIN_CUE_S : Math.min(clipDur, next ? next.start : clipDur),
      release: store.suspend(),
    };
    ui.setSelectedCueId(cue.id);
  };
  const moveCue = (e: ReactPointerEvent<HTMLElement>) => {
    const d = cueDrag.current;
    if (!d) return;
    const dt = (e.clientX - d.x0) / view.pps;
    const base = d.edge === "start" ? d.cue.start : d.cue.end;
    const rawAbs = draft.start + base + dt;
    const s = snap(rawAbs, e.altKey, [controller.time]);
    const rel = Math.min(d.hi, Math.max(d.lo, (s ?? rawAbs) - draft.start));
    setSnapLine(s !== null && Math.abs(rel - (s - draft.start)) < 1e-9 ? s : null);
    const next = d.edge === "start" ? retimeCue(d.cue, rel, d.cue.end) : retimeCue(d.cue, d.cue.start, rel);
    actions.setTrack((t) => ({ ...t, cues: t.cues.map((c) => (c.id === d.id ? next : c)) }));
  };
  const endCue = () => {
    cueDrag.current?.release();
    cueDrag.current = null;
    setSnapLine(null);
  };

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

  const clipX0 = xOf(draft.start);
  const clipX1 = xOf(draft.end);
  const plan = draft.reframe;
  const showKeyframes = (plan.method === "manual" || plan.method === "smart") && plan.keyframes.length > 0;

  return (
    <section aria-label="Timeline" className="flex shrink-0 flex-col border-t border-border bg-surface">
      <TransportBar
        onOpenShortcuts={onOpenShortcuts}
        zoomControls={
          <div className="flex items-center gap-0.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Toggle
                  size="sm"
                  pressed={snapping}
                  onPressedChange={setSnapping}
                  aria-label="Snapping"
                  className="size-7 min-w-7 px-0"
                >
                  <Magnet aria-hidden />
                </Toggle>
              </TooltipTrigger>
              <TooltipContent>Snap to words and scene cuts (hold Alt to bypass)</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon-sm" onClick={() => zoomAt(1 / 1.5)} aria-label="Zoom out">
                  <Minus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Zoom out (−)</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon-sm" onClick={() => zoomAt(1.5)} aria-label="Zoom in">
                  <Plus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Zoom in (=) · ⌘ + scroll</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon-sm" onClick={fitClip} aria-label="Fit clip">
                  <Maximize2 aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Fit the clip</TooltipContent>
            </Tooltip>
          </div>
        }
      />

      <div ref={lanesRef} className="flex select-none" style={{ height: LANES_H }}>
        {/* lane labels */}
        <div className="flex w-9 shrink-0 flex-col border-r border-border text-muted-foreground" aria-hidden>
          <div style={{ height: RULER_H }} className="border-b border-border" />
          <LaneIcon height={CLIP_H} icon={<AudioLines className="size-3.5" />} />
          <LaneIcon height={WORDS_H} icon={<Type className="size-3.5" />} />
          <LaneIcon height={CUES_H} icon={<Captions className="size-3.5" />} />
        </div>

        <div ref={trackRef} id={tracksId} className="relative min-w-0 flex-1 overflow-hidden">
          {width > 0 ? (
            <>
              {/* ruler */}
              <div
                className="absolute inset-x-0 top-0 cursor-ew-resize touch-none border-b border-border bg-surface-2/40"
                style={{ height: RULER_H }}
                onPointerDown={onScrubDown}
                onPointerMove={onScrubMove}
                onPointerUp={onScrubUp}
                onPointerCancel={onScrubUp}
              >
                <Ruler viewStart={view.start} pps={view.pps} width={width} />
              </div>

              {/* clip lane */}
              <div
                className="absolute inset-x-0 touch-pan-y border-b border-border"
                style={{ top: RULER_H, height: CLIP_H }}
                onPointerDown={onScrubDown}
                onPointerMove={onScrubMove}
                onPointerUp={onScrubUp}
                onPointerCancel={onScrubUp}
              >
                {waveform ? (
                  <WaveformCanvas
                    waveform={waveform}
                    viewStart={view.start}
                    pps={view.pps}
                    width={width}
                    height={CLIP_H}
                    clipStart={draft.start}
                    clipEnd={draft.end}
                  />
                ) : (
                  <div className="pointer-events-none absolute inset-0 flex items-center px-3 text-[11px] text-muted-foreground">
                    {source.hasAudio ? "Waveform not available yet" : "This video has no audio track"}
                  </div>
                )}
                {/* dim outside the clip */}
                <div className="pointer-events-none absolute inset-y-0 left-0 bg-black/45" style={{ width: Math.max(0, clipX0) }} />
                <div className="pointer-events-none absolute inset-y-0 right-0 bg-black/45" style={{ left: Math.min(width, clipX1) }} />
                {/* scene cuts */}
                {visibleCuts.map((t) => (
                  <div
                    key={t}
                    title={`Scene cut · ${formatTimestamp(t, { decimals: 2 })}`}
                    className="pointer-events-none absolute inset-y-0 w-px bg-amber-300/50"
                    style={{ left: xOf(t) }}
                  >
                    <span className="absolute -top-px -left-[3px] size-0 border-x-[3.5px] border-t-[5px] border-x-transparent border-t-amber-300/80" />
                  </div>
                ))}
                {/* clip region */}
                <div
                  className="group/clip absolute inset-y-1 cursor-grab touch-none rounded-md bg-primary/10 ring-1 ring-primary ring-inset active:cursor-grabbing"
                  style={{ left: clipX0, width: Math.max(2, clipX1 - clipX0) }}
                  onPointerDown={(e) => beginRange("move", e)}
                  onPointerMove={moveRange}
                  onPointerUp={endRange}
                  onPointerCancel={endRange}
                  aria-label="Clip range"
                  role="group"
                >
                  <span className="pointer-events-none absolute top-1 left-3 rounded bg-black/50 px-1 text-[10px] font-medium text-primary-foreground/90 tabular-nums">
                    {formatTimestamp(draft.end - draft.start, { decimals: 1 })}
                  </span>
                  <RangeHandle side="start" onPointerDown={(e) => beginRange("start", e)} onPointerMove={moveRange} onPointerUp={endRange} />
                  <RangeHandle side="end" onPointerDown={(e) => beginRange("end", e)} onPointerMove={moveRange} onPointerUp={endRange} />
                </div>
                {/* keyframes */}
                {showKeyframes
                  ? plan.keyframes.map((k) => {
                      const abs = draft.start + k.t;
                      if (abs < view.start || abs > viewEnd || k.t > clipDur + 1e-6) return null;
                      const manual = plan.method === "manual";
                      const selected = manual && ui.selectedKeyframe !== null && Math.abs(ui.selectedKeyframe - k.t) < 1e-6;
                      return (
                        <button
                          key={`${k.t}`}
                          type="button"
                          disabled={!manual}
                          title={`${manual ? "Keyframe" : "Smart path keyframe"} · ${formatTimestamp(k.t, { decimals: 2 })}`}
                          className={cn(
                            "absolute top-0.5 -ml-[5px] flex size-2.5 items-center justify-center",
                            manual ? "cursor-pointer text-primary-foreground" : "pointer-events-none text-primary/60",
                          )}
                          style={{ left: xOf(abs) }}
                          onPointerDown={(e) => e.stopPropagation()}
                          onClick={() => {
                            controller.pause();
                            controller.seek(abs);
                            ui.setSelectedKeyframe(k.t);
                            ui.setTab("framing");
                          }}
                        >
                          <Diamond
                            className={cn("size-2.5", selected ? "fill-primary text-white" : manual ? "fill-white/90" : "fill-primary/50")}
                            aria-hidden
                          />
                        </button>
                      );
                    })
                  : null}
              </div>

              {/* transcript words */}
              <div
                className="absolute inset-x-0 border-b border-border"
                style={{ top: RULER_H + CLIP_H, height: WORDS_H }}
              >
                <WordsLane words={visibleWords} xOf={xOf} pps={view.pps} clipStart={draft.start} clipEnd={draft.end} onSeek={(t) => controller.seek(t)} />
                {!transcript && source.hasAudio ? (
                  <span className="absolute inset-y-0 left-2 flex items-center text-[10px] text-muted-foreground">
                    No transcript
                  </span>
                ) : null}
              </div>

              {/* subtitle cues */}
              <div className="absolute inset-x-0" style={{ top: RULER_H + CLIP_H + WORDS_H, height: CUES_H }}>
                <CuesLane
                  track={track}
                  enabled={draft.subtitles_enabled}
                  clipStart={draft.start}
                  clipEnd={draft.end}
                  viewStart={view.start}
                  viewEnd={viewEnd}
                  xOf={xOf}
                  selectedId={ui.selectedCueId}
                  onSelect={(c) => {
                    ui.setSelectedCueId(c.id);
                    ui.setTab("subtitles");
                  }}
                  onSeek={(t) => controller.seek(t)}
                  beginCue={beginCue}
                  moveCue={moveCue}
                  endCue={endCue}
                />
              </div>

              {/* snap guide */}
              {snapLine !== null ? (
                <div
                  className="pointer-events-none absolute inset-y-0 w-px bg-primary shadow-[0_0_8px_var(--color-primary)]"
                  style={{ left: xOf(snapLine) }}
                />
              ) : null}

              {/* playhead */}
              <div ref={playheadRef} className="pointer-events-none absolute inset-y-0 left-0 z-10 w-0">
                <div className="absolute inset-y-0 -left-px w-0.5 bg-white shadow-[0_0_6px_rgb(0_0_0/0.6)]" />
                <div className="absolute top-0 -left-[6px] h-3 w-3 rounded-b-sm bg-white [clip-path:polygon(0_0,100%_0,100%_55%,50%_100%,0_55%)]" />
              </div>
            </>
          ) : null}
        </div>
      </div>

      <Overview
        duration={duration}
        clipStart={draft.start}
        clipEnd={draft.end}
        viewStart={view.start}
        viewEnd={viewEnd}
        onPan={(center) => setView((prev) => (prev ? clampView({ ...prev, start: center - width / prev.pps / 2 }, width, duration) : prev))}
        onNudge={pan}
        controls={tracksId}
      />
    </section>
  );
}

function LaneIcon({ height, icon }: { height: number; icon: ReactNode }) {
  return (
    <div style={{ height }} className="flex items-center justify-center border-b border-border last:border-b-0">
      {icon}
    </div>
  );
}

function RangeHandle({
  side,
  onPointerDown,
  onPointerMove,
  onPointerUp,
}: {
  side: "start" | "end";
  onPointerDown: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerMove: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerUp: () => void;
}) {
  return (
    <div
      aria-label={side === "start" ? "Drag to move the clip start" : "Drag to move the clip end"}
      className={cn(
        "absolute inset-y-0 flex w-2.5 cursor-ew-resize touch-none items-center justify-center bg-primary transition-colors hover:bg-violet-400",
        side === "start" ? "left-0 rounded-l-md" : "right-0 rounded-r-md",
      )}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
    >
      <span className="h-4 w-px rounded bg-white/80" />
    </div>
  );
}

const Ruler = memo(function Ruler({ viewStart, pps, width }: { viewStart: number; pps: number; width: number }) {
  const step = rulerStep(pps);
  const minor = step / (step >= 1 && Number.isInteger(step / 5) ? 5 : 2);
  const ticks: Array<{ t: number; major: boolean }> = [];
  const end = viewStart + width / pps;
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

const WordsLane = memo(function WordsLane({
  words,
  xOf,
  pps,
  clipStart,
  clipEnd,
  onSeek,
}: {
  words: FlatWord[];
  xOf: (t: number) => number;
  pps: number;
  clipStart: number;
  clipEnd: number;
  onSeek: (t: number) => void;
}) {
  return (
    <>
      {words.map((w, i) => {
        const left = xOf(w.start);
        const wpx = Math.max(2, (w.end - w.start) * pps);
        const inside = w.start >= clipStart - 1e-6 && w.end <= clipEnd + 1e-6;
        const showText = wpx >= 22;
        return (
          <button
            key={`${w.start}-${i}`}
            type="button"
            title={`${w.text} · ${formatTimestamp(w.start, { decimals: 2 })}`}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => onSeek(w.start)}
            className={cn(
              "absolute top-1 bottom-1 overflow-hidden rounded-[3px] px-0.5 text-left text-[10px] leading-[14px] whitespace-nowrap transition-colors",
              inside ? "bg-white/[0.07] text-zinc-200 hover:bg-white/15" : "bg-white/[0.03] text-zinc-500 hover:bg-white/10",
            )}
            style={{ left, width: wpx - 1 }}
          >
            {showText ? w.text : null}
          </button>
        );
      })}
    </>
  );
});

function CuesLane({
  track,
  enabled,
  clipStart,
  clipEnd,
  viewStart,
  viewEnd,
  xOf,
  selectedId,
  onSelect,
  onSeek,
  beginCue,
  moveCue,
  endCue,
}: {
  track: SubtitleTrack | null;
  enabled: boolean;
  clipStart: number;
  clipEnd: number;
  viewStart: number;
  viewEnd: number;
  xOf: (t: number) => number;
  selectedId: number | null;
  onSelect: (c: SubtitleCue) => void;
  onSeek: (t: number) => void;
  beginCue: (cue: SubtitleCue, edge: "start" | "end", e: ReactPointerEvent<HTMLElement>) => void;
  moveCue: (e: ReactPointerEvent<HTMLElement>) => void;
  endCue: () => void;
}) {
  if (!track || track.cues.length === 0) {
    return (
      <span className="absolute inset-y-0 flex items-center text-[10px] text-muted-foreground" style={{ left: Math.max(8, xOf(clipStart) + 8) }}>
        No captions
      </span>
    );
  }
  return (
    <>
      {track.cues.map((c) => {
        const a = clipStart + c.start;
        const b = clipStart + c.end;
        if (b < viewStart || a > viewEnd || a >= clipEnd) return null;
        const left = xOf(a);
        const w = Math.max(4, xOf(Math.min(b, clipEnd)) - left);
        const selected = c.id === selectedId;
        return (
          <div
            key={c.id}
            role="button"
            tabIndex={-1}
            title={c.text}
            className={cn(
              "absolute top-1 bottom-1 cursor-pointer overflow-hidden rounded-[4px] border text-[10px] leading-[20px] whitespace-nowrap transition-colors",
              selected
                ? "border-primary bg-primary/35 text-white"
                : "border-primary/40 bg-primary/15 text-violet-100 hover:bg-primary/25",
              !enabled && "opacity-40",
            )}
            style={{ left, width: w }}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => onSelect(c)}
            onDoubleClick={() => onSeek(a)}
          >
            <span className="px-1.5">{c.text}</span>
            <span
              aria-label="Move caption start"
              className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize touch-none hover:bg-white/40"
              onPointerDown={(e) => beginCue(c, "start", e)}
              onPointerMove={moveCue}
              onPointerUp={endCue}
              onPointerCancel={endCue}
            />
            <span
              aria-label="Move caption end"
              className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize touch-none hover:bg-white/40"
              onPointerDown={(e) => beginCue(c, "end", e)}
              onPointerMove={moveCue}
              onPointerUp={endCue}
              onPointerCancel={endCue}
            />
          </div>
        );
      })}
    </>
  );
}

/** Whole-source overview: clip in violet, the visible window as a draggable box. */
function Overview({
  duration,
  clipStart,
  clipEnd,
  viewStart,
  viewEnd,
  onPan,
  onNudge,
  controls,
}: {
  duration: number;
  clipStart: number;
  clipEnd: number;
  viewStart: number;
  viewEnd: number;
  onPan: (center: number) => void;
  onNudge: (seconds: number) => void;
  controls: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const pct = (t: number) => `${(Math.min(duration, Math.max(0, t)) / Math.max(duration, 1e-6)) * 100}%`;
  const toTime = (clientX: number) => {
    const el = ref.current;
    if (!el) return 0;
    const r = el.getBoundingClientRect();
    return ((clientX - r.left) / r.width) * duration;
  };
  return (
    <div className="flex h-5 items-center gap-2 border-t border-border pr-3 pl-9">
      <div
        ref={ref}
        role="scrollbar"
        aria-controls={controls}
        aria-orientation="horizontal"
        aria-valuemin={0}
        aria-valuemax={Math.round(duration)}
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
        <div
          className="absolute inset-y-0 rounded-full bg-primary/70"
          style={{ left: pct(clipStart), width: `calc(${pct(clipEnd)} - ${pct(clipStart)})` }}
        />
        <div
          className="absolute -inset-y-0.5 rounded-full border border-white/50 bg-white/10"
          style={{ left: pct(viewStart), width: `max(6px, calc(${pct(viewEnd)} - ${pct(viewStart)}))` }}
        />
      </div>
    </div>
  );
}
