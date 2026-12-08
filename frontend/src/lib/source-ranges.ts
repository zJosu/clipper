/**
 * Source ranges (ARCHITECTURE §16.1 / §16.7).
 *
 * - Work time: seconds on the imported working media (concatenation of the selected ranges).
 * - Original time: seconds on the original video. `Project.source_ranges` maps work → original; `[]` = identity.
 *
 * Also the pure range-editing helpers used by the dashboard RangePicker (all in original time).
 */
import type { Chapter, SourceRangeMap, TimeRange } from "@/lib/api/types";

const EPS = 1e-6;
/** Shortest range the picker creates (seconds). */
export const MIN_RANGE_S = 1;
/** Backend limit: GenerationSettings.ranges max_length. */
export const MAX_RANGES = 20;

const round3 = (v: number) => Math.round(v * 1000) / 1000;

// =========================================================================== work ↔ original
/**
 * Convert a work-time instant to original time. The piece containing `t` is the last one whose `work_start ≤ t`
 * (a boundary instant belongs to the following piece, the end of the media to the last). Outside the map the
 * nearest piece is extrapolated, so a slightly out-of-range value still lands next to its neighbour.
 */
export function workToOrig(t: number, ranges: readonly SourceRangeMap[] | null | undefined): number {
  if (!ranges || ranges.length === 0 || !Number.isFinite(t)) return t;
  let piece = ranges[0];
  for (const r of ranges) {
    if (r.work_start <= t + EPS) piece = r;
    else break;
  }
  return piece.orig_start + (t - piece.work_start);
}

/** Convert an original-time instant to work time; `null` when it falls outside every selected range. */
export function origToWork(t: number, ranges: readonly SourceRangeMap[] | null | undefined): number | null {
  if (!ranges || ranges.length === 0) return t;
  for (const r of ranges) {
    if (t >= r.orig_start - EPS && t <= r.orig_start + r.duration + EPS) return r.work_start + (t - r.orig_start);
  }
  return null;
}

/** True when the project only processed part of the original video (non-identity map). */
export function hasPartialSource(ranges: readonly SourceRangeMap[] | null | undefined): boolean {
  if (!ranges || ranges.length === 0) return false;
  if (ranges.length > 1) return true;
  const r = ranges[0];
  return Math.abs(r.orig_start - r.work_start) > 0.05;
}

/**
 * Original-time span of a work-time interval. When the interval crosses a piece boundary (should not happen for
 * proposed clips: boundaries are hard cuts) the start and end are converted independently.
 */
export function workSpanToOrig(
  start: number,
  end: number,
  ranges: readonly SourceRangeMap[] | null | undefined,
): { start: number; end: number; crossesCut: boolean } {
  const s = workToOrig(start, ranges);
  // the end instant belongs to the piece that contains (end - ε)
  const e = workToOrig(Math.max(start, end - 1e-3), ranges) + Math.min(1e-3, end - start);
  return { start: s, end: e, crossesCut: Math.abs(e - s - (end - start)) > 0.01 };
}

// =========================================================================== range editing (original time)
export function totalDuration(ranges: readonly TimeRange[]): number {
  return ranges.reduce((acc, r) => acc + Math.max(0, r.end - r.start), 0);
}

/** Clamp to [0, duration], drop ranges shorter than `minLen`, sort and merge overlapping/touching ranges. */
export function normalizeRanges(ranges: readonly TimeRange[], duration: number, minLen = MIN_RANGE_S): TimeRange[] {
  const clamped = ranges
    .map((r) => ({ start: Math.max(0, Math.min(r.start, r.end)), end: Math.min(duration, Math.max(r.start, r.end)) }))
    .filter((r) => r.end - r.start >= minLen - EPS)
    .sort((a, b) => a.start - b.start);
  const out: TimeRange[] = [];
  for (const r of clamped) {
    const last = out[out.length - 1];
    if (last && r.start <= last.end + EPS) last.end = Math.max(last.end, r.end);
    else out.push({ ...r });
  }
  return out.map((r) => ({ start: round3(r.start), end: round3(r.end) }));
}

/** Add a range (merging with overlaps). */
export function addRange(ranges: readonly TimeRange[], range: TimeRange, duration: number): TimeRange[] {
  return normalizeRanges([...ranges, range], duration);
}

/** Remove the [start, end] interval from the selection (may split a range in two). */
export function subtractRange(ranges: readonly TimeRange[], cut: TimeRange, duration: number): TimeRange[] {
  const out: TimeRange[] = [];
  for (const r of ranges) {
    if (cut.end <= r.start || cut.start >= r.end) {
      out.push(r);
      continue;
    }
    if (cut.start > r.start) out.push({ start: r.start, end: cut.start });
    if (cut.end < r.end) out.push({ start: cut.end, end: r.end });
  }
  return normalizeRanges(out, duration);
}

/** Fraction (0–1) of `range` covered by the selection. */
export function coverage(ranges: readonly TimeRange[], range: TimeRange): number {
  const len = range.end - range.start;
  if (len <= 0) return 0;
  let covered = 0;
  for (const r of ranges) covered += Math.max(0, Math.min(r.end, range.end) - Math.max(r.start, range.start));
  return Math.min(1, covered / len);
}

/** Chapter click: fully selected (≥ 99 %) → remove it, otherwise add it. */
export function toggleChapter(ranges: readonly TimeRange[], chapter: Chapter, duration: number): TimeRange[] {
  const span = { start: chapter.start, end: Math.min(chapter.end, duration) };
  return coverage(ranges, span) >= 0.99 ? subtractRange(ranges, span, duration) : addRange(ranges, span, duration);
}

/**
 * Move one edge of range `index` to `t`, keeping at least MIN_RANGE_S and not crossing its neighbours
 * (the list must be normalized). Returns a new list.
 */
export function moveEdge(
  ranges: readonly TimeRange[],
  index: number,
  edge: "start" | "end",
  t: number,
  duration: number,
): TimeRange[] {
  const r = ranges[index];
  if (!r) return [...ranges];
  const prevEnd = index > 0 ? ranges[index - 1].end : 0;
  const nextStart = index < ranges.length - 1 ? ranges[index + 1].start : duration;
  const next = ranges.slice();
  if (edge === "start") next[index] = { start: round3(clamp(t, prevEnd, r.end - MIN_RANGE_S)), end: r.end };
  else next[index] = { start: r.start, end: round3(clamp(t, r.start + MIN_RANGE_S, nextStart)) };
  return next;
}

/** Replace range `index` (e.g. from numeric inputs) and re-normalize. */
export function setRange(ranges: readonly TimeRange[], index: number, range: TimeRange, duration: number): TimeRange[] {
  const next = ranges.slice();
  next[index] = range;
  return normalizeRanges(next, duration);
}

/** Default length of a range added with the "Add range" button. */
function defaultAddLength(duration: number): number {
  return Math.max(MIN_RANGE_S, Math.min(120, duration / 6));
}

/**
 * Range for "Add range": inside the largest unselected gap, centred, kept apart from neighbouring ranges (so it
 * doesn't merge with them) and at most defaultAddLength long. `null` when no gap can hold a new range.
 */
export function nextFreeRange(ranges: readonly TimeRange[], duration: number): TimeRange | null {
  const candidates = gapsOf(ranges, duration)
    .map((g) => {
      const span = g.end - g.start;
      const pad = Math.min(5, span * 0.1);
      const lo = g.start + (g.start > 0 ? pad : 0);
      const hi = g.end - (g.end < duration ? pad : 0);
      return { lo, hi };
    })
    .filter((g) => g.hi - g.lo >= MIN_RANGE_S)
    .sort((x, y) => y.hi - y.lo - (x.hi - x.lo));
  const best = candidates[0];
  if (!best) return null;
  const len = Math.min(best.hi - best.lo, defaultAddLength(duration));
  const start = best.lo === 0 ? 0 : round3(best.lo + (best.hi - best.lo - len) / 2);
  return { start, end: round3(start + len) };
}

/** Unselected intervals of [0, duration] (ranges must be normalized). */
export function gapsOf(ranges: readonly TimeRange[], duration: number): TimeRange[] {
  const gaps: TimeRange[] = [];
  let cursor = 0;
  for (const r of ranges) {
    if (r.start > cursor) gaps.push({ start: cursor, end: r.start });
    cursor = Math.max(cursor, r.end);
  }
  if (cursor < duration) gaps.push({ start: cursor, end: duration });
  return gaps;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

/** "hh:mm:ss" (always with hours when the video is ≥ 1 h, else "mm:ss"). Whole seconds, floored. */
export function formatClock(seconds: number, withHours = false): string {
  const total = Math.max(0, Math.floor(seconds + 1e-6));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return h > 0 || withHours ? `${String(h).padStart(2, "0")}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Percentage of processing saved by selecting `selected` seconds out of `duration` (0–100, rounded). */
export function savedPercent(selected: number, duration: number): number {
  if (!(duration > 0)) return 0;
  return Math.max(0, Math.min(100, Math.round((1 - selected / duration) * 100)));
}

/** Index of the storyboard frame nearest to `t` (frames sorted by t). -1 when empty. */
export function nearestFrameIndex(frames: readonly { t: number }[], t: number): number {
  if (frames.length === 0) return -1;
  let lo = 0;
  let hi = frames.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid].t < t) lo = mid + 1;
    else hi = mid;
  }
  if (lo > 0 && Math.abs(frames[lo - 1].t - t) <= Math.abs(frames[lo].t - t)) return lo - 1;
  return lo;
}
