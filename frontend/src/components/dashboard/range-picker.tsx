"use client";

import { AlertTriangle, Loader2, Plus, RotateCw, Scissors, Trash2 } from "lucide-react";
import {
  useCallback,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";

import { Button } from "@/components/ui/button";
import { mediaUrl } from "@/lib/api/client";
import type { Chapter, Storyboard, TimeRange } from "@/lib/api/types";
import { parseTimestamp } from "@/lib/format";
import {
  addRange,
  coverage,
  formatClock,
  gapsOf,
  MAX_RANGES,
  MIN_RANGE_S,
  moveEdge,
  nearestFrameIndex,
  nextFreeRange,
  normalizeRanges,
  savedPercent,
  setRange,
  toggleChapter,
  totalDuration,
} from "@/lib/source-ranges";
import { cn } from "@/lib/utils";

export interface RangePickerProps {
  /** Original video duration (seconds). */
  duration: number;
  value: TimeRange[];
  onChange: (ranges: TimeRange[]) => void;
  storyboard?: Storyboard;
  storyboardLoading?: boolean;
  storyboardError?: string | null;
  onRetryStoryboard?: () => void;
  disabled?: boolean;
}

type Drag =
  | { kind: "create"; pointerId: number; anchor: number; current: number; moved: boolean }
  | { kind: "edge"; pointerId: number; index: number; edge: "start" | "end" };

const DRAG_THRESHOLD_PX = 4;

/**
 * Optional source-range selection (original video time): storyboard filmstrip, chapter blocks (click to toggle),
 * drag on the track to create ranges, drag handles (or arrow keys) to adjust them, numeric inputs per range.
 */
export function RangePicker({
  duration,
  value,
  onChange,
  storyboard,
  storyboardLoading,
  storyboardError,
  onRetryStoryboard,
  disabled,
}: RangePickerProps) {
  const trackRef = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [hover, setHover] = useState<{ t: number; x: number; width: number } | null>(null);
  const withHours = duration >= 3600;
  const frames = useMemo(
    () => [...(storyboard?.frames ?? [])].filter((f) => f.t <= duration + 1).sort((a, b) => a.t - b.t),
    [storyboard, duration],
  );
  const chapters = useMemo(
    () => (storyboard?.chapters ?? []).filter((c) => c.end > c.start && c.start < duration),
    [storyboard, duration],
  );
  const selected = totalDuration(value);
  const full = value.length >= MAX_RANGES;

  const timeAt = useCallback(
    (clientX: number): number => {
      const rect = trackRef.current?.getBoundingClientRect();
      if (!rect || rect.width <= 0) return 0;
      const f = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
      return f * duration;
    },
    [duration],
  );

  // ------------------------------------------------------------------ pointer interaction
  const onTrackPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (disabled || e.button !== 0) return;
    const t = timeAt(e.clientX);
    e.currentTarget.setPointerCapture(e.pointerId);
    setDrag({ kind: "create", pointerId: e.pointerId, anchor: t, current: t, moved: false });
  };

  const onHandlePointerDown = (e: ReactPointerEvent<HTMLElement>, index: number, edge: "start" | "end") => {
    if (disabled || e.button !== 0) return;
    e.stopPropagation();
    // capture on the track so its move/up handlers drive the drag
    e.currentTarget.closest<HTMLElement>("[data-range-track]")?.setPointerCapture(e.pointerId);
    setDrag({ kind: "edge", pointerId: e.pointerId, index, edge });
  };

  const onTrackPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const rect = trackRef.current?.getBoundingClientRect();
    const t = timeAt(e.clientX);
    if (rect) setHover({ t, x: e.clientX - rect.left, width: rect.width });
    if (!drag || drag.pointerId !== e.pointerId) return;
    if (drag.kind === "create") {
      const px = rect ? (Math.abs(t - drag.anchor) / duration) * rect.width : 0;
      setDrag({ ...drag, current: t, moved: drag.moved || px >= DRAG_THRESHOLD_PX });
    } else {
      onChange(moveEdge(value, drag.index, drag.edge, t, duration));
    }
  };

  const endDrag = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag || drag.pointerId !== e.pointerId) return;
    if (drag.kind === "create" && drag.moved && !full) {
      const start = Math.min(drag.anchor, drag.current);
      const end = Math.max(drag.anchor, drag.current);
      if (end - start >= MIN_RANGE_S) onChange(addRange(value, { start, end }, duration));
    } else if (drag.kind === "edge") {
      onChange(normalizeRanges(value, duration));
    }
    setDrag(null);
  };

  const preview =
    drag?.kind === "create" && drag.moved
      ? { start: Math.min(drag.anchor, drag.current), end: Math.max(drag.anchor, drag.current) }
      : null;

  // ------------------------------------------------------------------ keyboard on handles
  const onHandleKey = (e: KeyboardEvent<HTMLElement>, index: number, edge: "start" | "end") => {
    const r = value[index];
    if (!r) return;
    const cur = edge === "start" ? r.start : r.end;
    const step = e.shiftKey ? 10 : 1;
    let t: number | null = null;
    if (e.key === "ArrowLeft" || e.key === "ArrowDown") t = cur - step;
    else if (e.key === "ArrowRight" || e.key === "ArrowUp") t = cur + step;
    else if (e.key === "PageDown") t = cur - 60;
    else if (e.key === "PageUp") t = cur + 60;
    else if (e.key === "Home") t = 0;
    else if (e.key === "End") t = duration;
    else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      onChange(value.filter((_, i) => i !== index));
      return;
    }
    if (t === null) return;
    e.preventDefault();
    onChange(moveEdge(value, index, edge, t, duration));
  };

  const pct = (t: number) => `${(Math.min(duration, Math.max(0, t)) / duration) * 100}%`;
  const hoverFrame = hover && frames.length ? frames[nearestFrameIndex(frames, hover.t)] : null;

  const addNext = () => {
    const r = nextFreeRange(value, duration);
    if (r) onChange(addRange(value, r, duration));
  };

  return (
    <div className="space-y-3">
      {/* summary */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <p className="text-muted-foreground" aria-live="polite">
          {value.length === 0 ? (
            "Drag on the timeline, click a chapter, or add a range."
          ) : (
            <>
              <span className="font-medium text-foreground tabular-nums">
                {formatClock(selected, withHours)}
              </span>{" "}
              selected of <span className="tabular-nums">{formatClock(duration, withHours)}</span> in {value.length}{" "}
              range{value.length === 1 ? "" : "s"}
              {savedPercent(selected, duration) > 0 ? (
                <span className="text-primary"> · saves ~{savedPercent(selected, duration)}% processing</span>
              ) : null}
            </>
          )}
        </p>
        <div className="flex items-center gap-1.5">
          {value.length ? (
            <Button type="button" variant="ghost" size="xs" onClick={() => onChange([])} disabled={disabled}>
              Clear
            </Button>
          ) : null}
          <Button type="button" variant="outline" size="xs" onClick={addNext} disabled={disabled || full || !nextFreeRange(value, duration)}>
            <Plus aria-hidden />
            Add range
          </Button>
        </div>
      </div>

      {/* chapters */}
      {chapters.length ? (
        <ChapterStrip chapters={chapters} duration={duration} ranges={value} disabled={disabled} onToggle={(c) => onChange(toggleChapter(value, c, duration))} />
      ) : null}

      {/* track */}
      <div className="relative">
        <div
          ref={trackRef}
          data-range-track
          role="group"
          aria-label="Video timeline. Drag to select a range."
          onPointerDown={onTrackPointerDown}
          onPointerMove={onTrackPointerMove}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
          onPointerLeave={() => setHover(null)}
          className={cn(
            "relative h-16 w-full touch-pan-y overflow-hidden rounded-lg border border-border bg-surface-2 select-none sm:h-[72px]",
            disabled ? "cursor-not-allowed opacity-60" : "cursor-crosshair",
          )}
        >
          {/* filmstrip */}
          {frames.length ? (
            <div className="absolute inset-0 flex" aria-hidden>
              {frames.map((f) => (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  key={f.t}
                  src={mediaUrl(f.url)}
                  alt=""
                  draggable={false}
                  className="h-full min-w-0 flex-1 object-cover"
                />
              ))}
            </div>
          ) : (
            <div className="absolute inset-0 flex items-center justify-center gap-2 text-[11px] text-muted-foreground">
              {storyboardLoading ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" aria-hidden />
                  Generating thumbnails…
                </>
              ) : storyboardError ? null : (
                <span className="opacity-70">No thumbnails</span>
              )}
            </div>
          )}
          {/* dim what is not selected */}
          {(value.length ? gapsOf(value, duration) : [{ start: 0, end: duration }]).map((g) => (
            <div
              key={`gap-${g.start}`}
              className="pointer-events-none absolute inset-y-0 bg-background/65"
              style={{ left: pct(g.start), width: `calc(${pct(g.end)} - ${pct(g.start)})` }}
              aria-hidden
            />
          ))}
          {value.map((r, i) => (
            <div
              key={`${i}-${r.start}`}
              className="pointer-events-none absolute inset-y-0 rounded-[3px] border-2 border-primary"
              style={{ left: pct(r.start), width: `calc(${pct(r.end)} - ${pct(r.start)})` }}
              aria-hidden
            />
          ))}
          {preview ? (
            <div
              className="pointer-events-none absolute inset-y-0 border-2 border-dashed border-primary bg-primary/15"
              style={{ left: pct(preview.start), width: `calc(${pct(preview.end)} - ${pct(preview.start)})` }}
              aria-hidden
            />
          ) : null}
          {/* handles */}
          {value.map((r, i) =>
            (["start", "end"] as const).map((edge) => {
              const t = edge === "start" ? r.start : r.end;
              return (
                <div
                  key={`${i}-${edge}`}
                  role="slider"
                  tabIndex={disabled ? -1 : 0}
                  aria-label={`Range ${i + 1} ${edge}`}
                  aria-valuemin={0}
                  aria-valuemax={Math.round(duration)}
                  aria-valuenow={Math.round(t)}
                  aria-valuetext={formatClock(t, withHours)}
                  aria-disabled={disabled || undefined}
                  onPointerDown={(e) => onHandlePointerDown(e, i, edge)}
                  onKeyDown={(e) => onHandleKey(e, i, edge)}
                  className={cn(
                    "group absolute inset-y-0 z-10 flex w-5 -translate-x-1/2 cursor-ew-resize touch-none items-center justify-center outline-none sm:w-4",
                  )}
                  style={{ left: pct(t) }}
                >
                  <span className="h-8 w-1.5 rounded-full bg-primary shadow-[0_0_0_2px_var(--color-background)] transition-[height,width] group-hover:h-10 group-focus-visible:h-10 group-focus-visible:w-2 group-focus-visible:ring-2 group-focus-visible:ring-ring" />
                </div>
              );
            }),
          )}
          {/* hover playhead */}
          {hover && !disabled ? (
            <div className="pointer-events-none absolute inset-y-0 w-px bg-foreground/70" style={{ left: hover.x }} aria-hidden />
          ) : null}
        </div>

        {/* hover scrub preview */}
        {hover && !disabled ? (
          <div
            className="pointer-events-none absolute bottom-full z-20 mb-2 hidden -translate-x-1/2 overflow-hidden rounded-md border border-border bg-popover shadow-lg sm:block"
            style={{ left: Math.min(Math.max(hover.x, 72), Math.max(72, hover.width - 72)) }}
            aria-hidden
          >
            {hoverFrame ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={mediaUrl(hoverFrame.url)} alt="" className="aspect-video w-36 object-cover" />
            ) : null}
            <p className="px-2 py-1 text-center font-mono text-[11px] tabular-nums">{formatClock(hover.t, withHours)}</p>
          </div>
        ) : null}

        {/* time axis */}
        <div className="mt-1 flex justify-between font-mono text-[10px] text-muted-foreground tabular-nums" aria-hidden>
          <span>{formatClock(0, withHours)}</span>
          <span>{formatClock(duration / 2, withHours)}</span>
          <span>{formatClock(duration, withHours)}</span>
        </div>
      </div>

      {storyboardError ? (
        <div className="flex items-center gap-2 rounded-lg border border-warning/25 bg-warning/8 px-3 py-2 text-xs text-muted-foreground">
          <AlertTriangle className="size-3.5 shrink-0 text-warning" aria-hidden />
          <span className="flex-1">Thumbnails unavailable: {storyboardError} You can still select ranges by time.</span>
          {onRetryStoryboard ? (
            <Button type="button" variant="ghost" size="xs" onClick={onRetryStoryboard}>
              <RotateCw aria-hidden />
              Retry
            </Button>
          ) : null}
        </div>
      ) : null}

      {/* list */}
      {value.length ? (
        <ol className="space-y-1.5" aria-label="Selected ranges">
          {value.map((r, i) => (
            <RangeRow
              key={`${i}-${r.start}-${r.end}`}
              index={i}
              range={r}
              withHours={withHours}
              disabled={disabled}
              onChange={(next) => onChange(setRange(value, i, next, duration))}
              onRemove={() => onChange(value.filter((_, j) => j !== i))}
              duration={duration}
            />
          ))}
        </ol>
      ) : null}
      {full ? <p className="text-[11px] text-muted-foreground">Up to {MAX_RANGES} ranges.</p> : null}
    </div>
  );
}

// =========================================================================== chapters
function ChapterStrip({
  chapters,
  duration,
  ranges,
  disabled,
  onToggle,
}: {
  chapters: Chapter[];
  duration: number;
  ranges: TimeRange[];
  disabled?: boolean;
  onToggle: (c: Chapter) => void;
}) {
  return (
    <div className="space-y-1">
      <p className="text-[11px] text-muted-foreground">Chapters — click to add or remove</p>
      {/* proportional strip (≥ sm) */}
      <div className="relative hidden h-8 sm:block" role="group" aria-label="Chapters">
        {chapters.map((c) => {
          const on = coverage(ranges, { start: c.start, end: Math.min(c.end, duration) }) >= 0.99;
          const left = (c.start / duration) * 100;
          const width = ((Math.min(c.end, duration) - c.start) / duration) * 100;
          return (
            <button
              key={`${c.start}-${c.title}`}
              type="button"
              aria-pressed={on}
              disabled={disabled}
              onClick={() => onToggle(c)}
              title={`${c.title} (${formatClock(c.start)}–${formatClock(c.end)})`}
              className={cn(
                "absolute inset-y-0 truncate rounded-md border px-1.5 text-left text-[11px] transition-colors duration-150 outline-none",
                "focus-visible:z-10 focus-visible:ring-2 focus-visible:ring-ring/60",
                on
                  ? "border-primary/60 bg-primary/20 text-foreground"
                  : "border-border bg-surface-2/60 text-muted-foreground hover:border-foreground/20 hover:text-foreground",
              )}
              style={{ left: `calc(${left}% + 1px)`, width: `calc(${width}% - 2px)` }}
            >
              {c.title}
            </button>
          );
        })}
      </div>
      {/* compact chips on mobile */}
      <div className="flex flex-wrap gap-1.5 sm:hidden" role="group" aria-label="Chapters">
        {chapters.map((c) => {
          const on = coverage(ranges, { start: c.start, end: Math.min(c.end, duration) }) >= 0.99;
          return (
            <button
              key={`${c.start}-${c.title}`}
              type="button"
              aria-pressed={on}
              disabled={disabled}
              onClick={() => onToggle(c)}
              className={cn(
                "rounded-full border px-2.5 py-1 text-xs transition-colors",
                on ? "border-primary/60 bg-primary/15 text-foreground" : "border-border text-muted-foreground",
              )}
            >
              <span className="font-mono tabular-nums opacity-70">{formatClock(c.start)}</span> {c.title}
            </button>
          );
        })}
      </div>
    </div>
  );
}

// =========================================================================== list row
function TimeInput({
  label,
  value,
  withHours,
  disabled,
  onCommit,
}: {
  label: string;
  value: number;
  withHours: boolean;
  disabled?: boolean;
  onCommit: (t: number) => boolean;
}) {
  const id = useId();
  const [text, setText] = useState(formatClock(value, withHours));
  const [invalid, setInvalid] = useState(false);

  const commit = () => {
    const t = parseTimestamp(text);
    if (t === null || !onCommit(t)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
  };

  return (
    <label htmlFor={id} className="flex items-center gap-1.5">
      <span className="sr-only">{label}</span>
      <input
        id={id}
        value={text}
        inputMode="numeric"
        disabled={disabled}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          } else if (e.key === "Escape") {
            setText(formatClock(value, withHours));
            setInvalid(false);
          }
        }}
        aria-invalid={invalid || undefined}
        className={cn(
          "h-8 rounded-md border border-input bg-background/60 px-2 font-mono text-xs tabular-nums outline-none",
          withHours ? "w-[5.5rem]" : "w-16",
          "focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 aria-invalid:border-destructive/60",
        )}
      />
    </label>
  );
}

function RangeRow({
  index,
  range,
  withHours,
  disabled,
  duration,
  onChange,
  onRemove,
}: {
  index: number;
  range: TimeRange;
  withHours: boolean;
  disabled?: boolean;
  duration: number;
  onChange: (r: TimeRange) => void;
  onRemove: () => void;
}) {
  const commit = (edge: "start" | "end") => (t: number) => {
    const next = { ...range, [edge]: t };
    if (t < 0 || t > duration + 0.5 || next.end - next.start < MIN_RANGE_S) return false;
    onChange({ start: next.start, end: Math.min(duration, next.end) });
    return true;
  };
  return (
    <li className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-surface-2/30 px-2.5 py-1.5 text-xs">
      <Scissors className="size-3.5 shrink-0 text-primary" aria-hidden />
      <span className="w-14 shrink-0 font-medium">Range {index + 1}</span>
      <TimeInput label={`Range ${index + 1} start time`} value={range.start} withHours={withHours} disabled={disabled} onCommit={commit("start")} />
      <span className="text-muted-foreground" aria-hidden>
        –
      </span>
      <TimeInput label={`Range ${index + 1} end time`} value={range.end} withHours={withHours} disabled={disabled} onCommit={commit("end")} />
      <span className="ml-auto font-mono text-muted-foreground tabular-nums">{formatClock(range.end - range.start, withHours)}</span>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        onClick={onRemove}
        disabled={disabled}
        aria-label={`Remove range ${index + 1}`}
      >
        <Trash2 aria-hidden />
      </Button>
    </li>
  );
}
