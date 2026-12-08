/**
 * Pure helpers of the clip editor: clip-relative re-anchoring when the in point moves, subtitle cue operations,
 * keyframe edits, snapping and timeline ticks. Unit-tested in __tests__/editor-utils.test.ts.
 */
import type { CropKeyframe, SubtitleCue, SubtitleTrack, SubtitleWord } from "@/lib/api/types";
import { interpolateCenter, sortKeyframes } from "@/lib/geometry";

export const MIN_CLIP_S = 1;
export const MIN_CUE_S = 0.1;
/** Keyframes closer than this (s) to the playhead are edited instead of adding a new one. */
export const KEYFRAME_TOLERANCE_S = 0.05;

const r3 = (v: number): number => Math.round(v * 1000) / 1000;
const r4 = (v: number): number => Math.round(v * 10000) / 10000;

// --------------------------------------------------------------------------- re-anchoring (in point moved)
/**
 * Keyframes are clip-relative: when the in point moves by `-delta` they shift by `+delta` so the framing stays on the
 * same source frames. Keyframes that would fall before 0 are replaced by one keyframe at 0 with the interpolated
 * position (the path is preserved exactly).
 */
export function shiftKeyframes(kfs: readonly CropKeyframe[], delta: number): CropKeyframe[] {
  if (kfs.length === 0 || delta === 0) return [...kfs];
  const moved = sortKeyframes(kfs).map((k) => ({ ...k, t: r3(k.t + delta) }));
  if (moved[0].t >= 0) return moved;
  const at0 = interpolateCenter(moved, 0);
  const kept = moved.filter((k) => k.t > 0);
  return [{ t: 0, x: r4(at0.cx), y: r4(at0.cy) }, ...kept];
}

/** Shift clip-relative cues by `delta`, dropping/clamping what falls outside [0, duration]. */
export function shiftTrack(track: SubtitleTrack, delta: number, duration: number): SubtitleTrack {
  const cues: SubtitleCue[] = [];
  for (const cue of track.cues) {
    const start = Math.max(0, cue.start + delta);
    const end = Math.min(duration, cue.end + delta);
    if (end - start < MIN_CUE_S) continue;
    const words = cue.words
      .map((w) => ({ ...w, start: r3(Math.max(start, w.start + delta)), end: r3(Math.min(end, w.end + delta)) }))
      .filter((w) => w.end >= w.start);
    cues.push({ ...cue, start: r3(start), end: r3(end), words: words.length === cue.words.length ? words : [] });
  }
  return { ...track, cues };
}

// --------------------------------------------------------------------------- cue operations
export function sortCues(cues: readonly SubtitleCue[]): SubtitleCue[] {
  return [...cues].sort((a, b) => a.start - b.start || a.id - b.id);
}

export function nextCueId(cues: readonly SubtitleCue[]): number {
  return cues.reduce((m, c) => Math.max(m, c.id), 0) + 1;
}

/** Move a cue's bounds, scaling its word timing proportionally. */
export function retimeCue(cue: SubtitleCue, start: number, end: number): SubtitleCue {
  const oldDur = cue.end - cue.start;
  const newDur = end - start;
  const map = (t: number): number => (oldDur > 0 ? start + ((t - cue.start) / oldDur) * newDur : start);
  return {
    ...cue,
    start: r3(start),
    end: r3(end),
    words: cue.words.map((w) => ({ ...w, start: r3(map(w.start)), end: r3(map(w.end)) })),
  };
}

const tokens = (text: string): string[] => text.trim().split(/\s+/).filter(Boolean);

/** New text for a cue: keeps per-word timing when the word count is unchanged, drops it otherwise. */
export function editCueText(cue: SubtitleCue, text: string): SubtitleCue {
  const toks = tokens(text);
  const timed = cue.words.filter((w) => w.text.trim());
  const words: SubtitleWord[] =
    timed.length > 0 && toks.length === timed.length ? timed.map((w, i) => ({ ...w, text: toks[i] })) : [];
  return { ...cue, text, words };
}

/** Split a cue at clip time `at` (word boundary when word timing exists). Null when the split is not possible. */
export function splitCue(cue: SubtitleCue, at: number, newId: number): [SubtitleCue, SubtitleCue] | null {
  if (at - cue.start < MIN_CUE_S || cue.end - at < MIN_CUE_S) return null;
  const timed = cue.words.filter((w) => w.text.trim());
  if (timed.length >= 2) {
    // first word whose center is after the split point starts the second cue
    let idx = timed.findIndex((w) => (w.start + w.end) / 2 >= at);
    if (idx <= 0) idx = idx === 0 ? 1 : timed.length - 1;
    const a = timed.slice(0, idx);
    const b = timed.slice(idx);
    const cut = Math.min(Math.max(b[0].start, cue.start + MIN_CUE_S), cue.end - MIN_CUE_S);
    return [
      { ...cue, end: r3(cut), text: a.map((w) => w.text.trim()).join(" "), words: a },
      { id: newId, start: r3(cut), end: cue.end, text: b.map((w) => w.text.trim()).join(" "), words: b },
    ];
  }
  const toks = tokens(cue.text);
  if (toks.length < 2) return null;
  // proportional to characters (same estimate the backend uses for untimed text)
  const frac = (at - cue.start) / (cue.end - cue.start);
  const total = toks.reduce((s, t) => s + t.length, 0);
  let acc = 0;
  let idx = 1;
  for (let i = 0; i < toks.length - 1; i++) {
    acc += toks[i].length;
    idx = i + 1;
    if (acc / total >= frac) break;
  }
  return [
    { ...cue, end: r3(at), text: toks.slice(0, idx).join(" "), words: [] },
    { id: newId, start: r3(at), end: cue.end, text: toks.slice(idx).join(" "), words: [] },
  ];
}

export function mergeCues(a: SubtitleCue, b: SubtitleCue): SubtitleCue {
  const [first, second] = a.start <= b.start ? [a, b] : [b, a];
  const keepWords = first.words.length > 0 && second.words.length > 0;
  return {
    ...first,
    end: Math.max(first.end, second.end),
    text: `${first.text.trim()} ${second.text.trim()}`.trim(),
    words: keepWords ? [...first.words, ...second.words] : [],
  };
}

/** A new cue at `at` lasting up to `length` s without overlapping the next cue. Null when there is no room. */
export function newCueAt(cues: readonly SubtitleCue[], at: number, clipDuration: number, length = 1.5): SubtitleCue | null {
  const sorted = sortCues(cues);
  if (sorted.some((c) => c.start <= at && at < c.end)) return null;
  const next = sorted.find((c) => c.start > at);
  const end = Math.min(at + length, next ? next.start : clipDuration, clipDuration);
  if (end - at < MIN_CUE_S * 2) return null;
  return { id: nextCueId(cues), start: r3(at), end: r3(end), text: "New caption", words: [] };
}

/** Validation message for cue bounds (null = valid). */
export function cueTimeError(
  cues: readonly SubtitleCue[],
  id: number,
  start: number,
  end: number,
  clipDuration: number,
): string | null {
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "Enter a valid time";
  if (start < 0) return "Start must be at or after the clip start";
  if (end > clipDuration + 1e-6) return "End must be within the clip";
  if (end - start < MIN_CUE_S) return `A caption must last at least ${MIN_CUE_S}s`;
  const overlap = cues.find((c) => c.id !== id && c.start < end - 1e-6 && start < c.end - 1e-6);
  if (overlap) return "Overlaps another caption";
  return null;
}

// --------------------------------------------------------------------------- keyframes
/** Set the crop center at clip time t: edits a keyframe within tolerance, otherwise inserts one. */
export function upsertKeyframe(kfs: readonly CropKeyframe[], t: number, x: number, y: number): CropKeyframe[] {
  const kf = { t: r3(Math.max(0, t)), x: r4(x), y: r4(y) };
  const idx = kfs.findIndex((k) => Math.abs(k.t - t) <= KEYFRAME_TOLERANCE_S);
  if (idx >= 0) return sortKeyframes(kfs.map((k, i) => (i === idx ? { ...k, x: kf.x, y: kf.y } : k)));
  return sortKeyframes([...kfs, kf]);
}

// --------------------------------------------------------------------------- snapping
/** Index of the first value ≥ t in a sorted array. */
export function lowerBound(sorted: readonly number[], t: number): number {
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (sorted[mid] < t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** Nearest candidate within `threshold` seconds (null when none). */
export function snapTime(t: number, sorted: readonly number[], threshold: number): number | null {
  if (sorted.length === 0 || threshold <= 0) return null;
  const i = lowerBound(sorted, t);
  let best: number | null = null;
  for (const j of [i - 1, i]) {
    if (j < 0 || j >= sorted.length) continue;
    const d = Math.abs(sorted[j] - t);
    if (d <= threshold && (best === null || d < Math.abs(best - t))) best = sorted[j];
  }
  return best;
}

// --------------------------------------------------------------------------- ruler
const STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600];

/** Major tick step (s) so labels are at least `minPx` apart. */
export function rulerStep(pps: number, minPx = 72): number {
  for (const s of STEPS) if (s * pps >= minPx) return s;
  return STEPS[STEPS.length - 1];
}
