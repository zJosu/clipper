"use client";

import { Diamond, Scissors, Sparkles } from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Slider } from "@/components/ui/slider";
import type { ClipSegment, TransitionType, Waveform } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { segmentOffsets } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { dropIndex, TRANSITION_LABELS, TRANSITION_TYPES } from "../composition";
import { useDraft, useEditor } from "../editor-context";
import { useEditorActions, type CompositionSnapshot } from "../use-editor-actions";
import type { TimelineCtx } from "./timeline-ctx";

const DRAG_THRESHOLD_PX = 4;

type SegDrag =
  | { kind: "move"; index: number; id: string; x0: number; moved: boolean; release: (() => void) | null }
  | { kind: "trim"; index: number; edge: "start" | "end"; x0: number; snap: CompositionSnapshot; release: () => void };

/** VIDEO track: one block per segment in output order (waveform of its source range inside). */
export function VideoTrack({ ctx, height }: { ctx: TimelineCtx; height: number }) {
  const { controller, store, ui, waveform, source } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const segs = draft.segments;
  const offsets = segmentOffsets(segs);
  const drag = useRef<SegDrag | null>(null);
  const [moveState, setMoveState] = useState<{ index: number; dx: number; drop: number } | null>(null);

  const onDown = (e: ReactPointerEvent<HTMLElement>, index: number, part: "body" | "start" | "end") => {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    controller.pause();
    const seg = segs[index];
    ui.setSelection({ kind: "segment", id: seg.id });
    if (part === "body") {
      drag.current = { kind: "move", index, id: seg.id, x0: e.clientX, moved: false, release: null };
    } else {
      drag.current = { kind: "trim", index, edge: part, x0: e.clientX, snap: actions.snapshot(), release: store.suspend() };
    }
  };

  const onMove = (e: ReactPointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x0;
    if (d.kind === "move") {
      if (!d.moved && Math.abs(dx) < DRAG_THRESHOLD_PX) return;
      d.moved = true;
      const t = ctx.timeAt(e.clientX);
      setMoveState({ index: d.index, dx, drop: dropIndex(segs, d.index, t) });
      return;
    }
    const seg = d.snap.segments[d.index];
    const raw = (d.edge === "start" ? seg.start : seg.end) + dx / ctx.view.pps;
    const snapped = ctx.snapSrc(raw, e.altKey);
    const value = snapped ?? raw;
    actions.trimSegmentEdge(d.index, d.edge, value, d.snap);
    if (snapped !== null) {
      const off = segmentOffsets(d.snap.segments)[d.index];
      ctx.setSnapLine(d.edge === "start" ? off : off + (snapped - seg.start));
    } else ctx.setSnapLine(null);
  };

  const onUp = (e: ReactPointerEvent<HTMLElement>) => {
    const d = drag.current;
    drag.current = null;
    ctx.setSnapLine(null);
    if (!d) return;
    if (d.kind === "trim") {
      d.release();
      return;
    }
    if (d.moved && moveState) {
      actions.moveSegment(d.index, moveState.drop);
    } else if (!d.moved) {
      controller.seek(ctx.timeAt(e.clientX));
    }
    setMoveState(null);
  };

  const onCancel = () => {
    const d = drag.current;
    drag.current = null;
    ctx.setSnapLine(null);
    if (d?.kind === "trim") d.release();
    setMoveState(null);
  };

  // drop indicator position (output time in the layout without the dragged segment)
  let dropX: number | null = null;
  if (moveState) {
    const rest = segs.filter((_, i) => i !== moveState.index);
    const restOffsets = segmentOffsets(rest);
    const t = moveState.drop < rest.length ? restOffsets[moveState.drop] : restOffsets.length ? restOffsets[rest.length - 1] + (rest[rest.length - 1].end - rest[rest.length - 1].start) : 0;
    dropX = ctx.xOf(t);
  }

  const selectedId = ui.selection?.kind === "segment" ? ui.selection.id : null;
  const plan = draft.reframe;
  const showKeyframes = (plan.method === "manual" || plan.method === "smart") && plan.keyframes.length > 0;

  return (
    <div className="absolute inset-0">
      {segs.map((seg, i) => {
        const a = offsets[i];
        const b = a + (seg.end - seg.start);
        if (b < ctx.view.start || a > ctx.viewEnd) return null;
        const left = ctx.xOf(a);
        const w = Math.max(3, (b - a) * ctx.view.pps);
        const moving = moveState?.index === i;
        const selected = seg.id === selectedId;
        return (
          <div
            key={seg.id}
            role="button"
            tabIndex={0}
            aria-pressed={selected}
            aria-label={`Segment ${i + 1}: source ${formatTimestamp(seg.start, { decimals: 1 })} to ${formatTimestamp(seg.end, { decimals: 1 })}, ${formatTimestamp(seg.end - seg.start, { decimals: 1 })} long`}
            data-segment-id={seg.id}
            className={cn(
              "group/seg absolute top-1 bottom-1 cursor-grab touch-none overflow-hidden rounded-md border bg-violet-500/12 outline-none select-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing",
              selected ? "border-primary ring-1 ring-primary" : "border-violet-400/35 hover:border-violet-300/70",
              moving && "z-20 opacity-80 shadow-lg shadow-black/50",
            )}
            style={{ left, width: w, transform: moving ? `translateX(${moveState.dx}px)` : undefined }}
            onPointerDown={(e) => onDown(e, i, "body")}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onCancel}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                ui.setSelection({ kind: "segment", id: seg.id });
                controller.seek(a);
              }
            }}
          >
            {waveform ? (
              <SegmentWaveform waveform={waveform} seg={seg} left={left} width={w} height={height - 8} ctxWidth={ctx.width} />
            ) : null}
            <span className="pointer-events-none absolute top-0.5 left-2 max-w-[calc(100%-1rem)] truncate rounded bg-black/55 px-1 text-[10px] leading-4 font-medium text-violet-100 tabular-nums">
              {i + 1} · {formatTimestamp(seg.start, { decimals: 1 })}–{formatTimestamp(seg.end, { decimals: 1 })}
            </span>
            <TrimHandle
              side="start"
              label={`Trim the start of segment ${i + 1}`}
              onPointerDown={(e) => onDown(e, i, "start")}
              onPointerMove={onMove}
              onPointerUp={onUp}
              onPointerCancel={onCancel}
            />
            <TrimHandle
              side="end"
              label={`Trim the end of segment ${i + 1}`}
              onPointerDown={(e) => onDown(e, i, "end")}
              onPointerMove={onMove}
              onPointerUp={onUp}
              onPointerCancel={onCancel}
            />
          </div>
        );
      })}

      {/* transitions between segments */}
      {segs.map((seg, i) => {
        if (i === 0) return null;
        const x = ctx.xOf(offsets[i]);
        if (x < -10 || x > ctx.width + 10 || moveState) return null;
        return <TransitionChip key={`tr-${seg.id}`} index={i} seg={seg} x={x} />;
      })}

      {/* reframe keyframes (output time) */}
      {showKeyframes
        ? plan.keyframes.map((k) => {
            if (k.t < ctx.view.start || k.t > ctx.viewEnd) return null;
            const manual = plan.method === "manual";
            const selected = manual && ui.selectedKeyframe !== null && Math.abs(ui.selectedKeyframe - k.t) < 1e-6;
            return (
              <button
                key={`kf-${k.t}`}
                type="button"
                disabled={!manual}
                title={`${manual ? "Keyframe" : "Smart path keyframe"} · ${formatTimestamp(k.t, { decimals: 2 })}`}
                aria-label={`Framing keyframe at ${formatTimestamp(k.t, { decimals: 2 })}`}
                className={cn(
                  "absolute bottom-0 z-10 -ml-[5px] flex size-2.5 items-center justify-center",
                  manual ? "cursor-pointer" : "pointer-events-none",
                )}
                style={{ left: ctx.xOf(k.t) }}
                onPointerDown={(e) => e.stopPropagation()}
                onClick={() => {
                  controller.pause();
                  controller.seek(k.t);
                  ui.setSelectedKeyframe(k.t);
                  ui.setTab("framing");
                }}
              >
                <Diamond
                  className={cn("size-2.5", selected ? "fill-primary text-white" : manual ? "fill-white/90 text-white" : "fill-primary/50 text-primary/60")}
                  aria-hidden
                />
              </button>
            );
          })
        : null}

      {dropX !== null ? (
        <div className="pointer-events-none absolute inset-y-0 z-30 w-0.5 -translate-x-1/2 rounded bg-sky-400 shadow-[0_0_8px_rgb(56_189_248)]" style={{ left: dropX }} />
      ) : null}

      {segs.length === 0 ? (
        <span className="absolute inset-y-0 left-3 flex items-center text-[11px] text-muted-foreground">No segments</span>
      ) : null}
      {source.hasAudio && !waveform ? (
        <span className="pointer-events-none absolute right-2 bottom-1 text-[10px] text-muted-foreground">Waveform not available</span>
      ) : null}
    </div>
  );
}

function TrimHandle({
  side,
  label,
  ...handlers
}: {
  side: "start" | "end";
  label: string;
  onPointerDown: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerMove: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerUp: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerCancel: () => void;
}) {
  return (
    <span
      aria-label={label}
      title={label}
      className={cn(
        "absolute inset-y-0 z-10 flex w-2 cursor-ew-resize touch-none items-center justify-center bg-violet-400/0 transition-colors group-hover/seg:bg-violet-400/70 hover:bg-violet-300!",
        side === "start" ? "left-0" : "right-0",
      )}
      {...handlers}
    >
      <span className="h-4 w-px rounded bg-white/0 group-hover/seg:bg-white/80" />
    </span>
  );
}

/** Waveform of a segment's source range, drawn only for the visible part of the block. */
function SegmentWaveform({
  waveform,
  seg,
  left,
  width,
  height,
  ctxWidth,
}: {
  waveform: Waveform;
  seg: ClipSegment;
  left: number;
  width: number;
  height: number;
  ctxWidth: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  // visible slice of the block (px, relative to the block)
  const x0 = Math.max(0, -left);
  const x1 = Math.min(width, ctxWidth - left);
  const visW = Math.max(0, Math.floor(x1 - x0));
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || visW <= 0 || height <= 0) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(visW * dpr);
    canvas.height = Math.round(height * dpr);
    const g = canvas.getContext("2d");
    if (!g) return;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, visW, height);
    const peaks = waveform.peaks;
    const rate = waveform.peaks_per_second;
    if (!peaks.length || rate <= 0) return;
    const pps = width / Math.max(1e-6, seg.end - seg.start);
    const mid = height / 2 + 4;
    const amp = height / 2 - 6;
    g.fillStyle = "rgba(196, 181, 253, 0.85)";
    const col = 2;
    for (let x = 0; x < visW; x += col) {
      const t0 = seg.start + (x0 + x) / pps;
      const t1 = seg.start + (x0 + x + col) / pps;
      const i0 = Math.max(0, Math.floor(t0 * rate));
      const i1 = Math.min(peaks.length, Math.max(i0 + 1, Math.ceil(t1 * rate)));
      if (i0 >= peaks.length) break;
      let v = 0;
      for (let i = i0; i < i1; i++) if (peaks[i] > v) v = peaks[i];
      const h = Math.max(0.5, Math.pow(Math.min(1, v), 0.7) * amp);
      g.fillRect(x, mid - h, col - 0.5, h * 2);
    }
  }, [waveform, seg.start, seg.end, width, height, x0, visW]);
  if (visW <= 0) return null;
  return <canvas ref={ref} className="pointer-events-none absolute top-0" style={{ left: x0, width: visW, height }} aria-hidden />;
}

/** Chip on a cut: shows the transition into segment `index`; click → type + duration popover. */
function TransitionChip({ index, seg, x }: { index: number; seg: ClipSegment; x: number }) {
  const actions = useEditorActions();
  const tr = seg.transition_in;
  const active = tr.type !== "none";
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`Transition into segment ${index + 1}: ${TRANSITION_LABELS[tr.type]}`}
          title={`Transition: ${TRANSITION_LABELS[tr.type]}${active ? ` · ${tr.duration.toFixed(2)}s` : ""}`}
          className={cn(
            "absolute top-1/2 z-20 flex size-5 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border text-[9px] shadow-md shadow-black/50 transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
            active ? "border-amber-200 bg-amber-400 text-black" : "border-white/40 bg-zinc-900 text-white/80 hover:bg-zinc-700",
          )}
          style={{ left: x }}
          onPointerDown={(e) => e.stopPropagation()}
          data-transition-index={index}
        >
          {active ? <Sparkles className="size-3" aria-hidden /> : <Scissors className="size-2.5" aria-hidden />}
        </button>
      </PopoverTrigger>
      {/* portaled, but React still bubbles its pointer events to the lane's scrub / drag handlers → stop them here */}
      <PopoverContent className="w-64 p-3" align="center" onPointerDown={(e) => e.stopPropagation()}>
        <p className="mb-2 text-xs font-semibold">Transition into segment {index + 1}</p>
        <div className="grid grid-cols-2 gap-1.5" role="radiogroup" aria-label="Transition type">
          {TRANSITION_TYPES.map((t: TransitionType) => (
            <Button
              key={t}
              size="xs"
              variant={tr.type === t ? "default" : "outline"}
              role="radio"
              aria-checked={tr.type === t}
              onClick={() => actions.setTransition(index, { ...tr, type: t })}
              className="justify-start text-[11px]"
            >
              {TRANSITION_LABELS[t]}
            </Button>
          ))}
        </div>
        <div className="mt-3 space-y-2">
          <div className="flex items-baseline justify-between">
            <Label id={`tr-dur-${seg.id}`} className="text-xs text-muted-foreground">
              Duration
            </Label>
            <span className="text-[11px] tabular-nums">{tr.duration.toFixed(2)} s</span>
          </div>
          <Slider
            aria-labelledby={`tr-dur-${seg.id}`}
            value={[tr.duration]}
            min={0.05}
            max={1.5}
            step={0.05}
            disabled={tr.type === "none"}
            onValueChange={(v) => {
              const d = v[0];
              if (typeof d === "number") actions.setTransition(index, { ...tr, duration: Math.round(d * 100) / 100 });
            }}
          />
        </div>
      </PopoverContent>
    </Popover>
  );
}
