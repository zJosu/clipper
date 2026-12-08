/**
 * Clip composition time math — EXACTLY ARCHITECTURE §16.2 (mirror of backend `services/timeline.py`).
 *
 * - Segments are pieces of the working media in source (work) time; the output timeline is the segments
 *   concatenated in list order, starting at 0.
 * - Reframe keyframes, subtitle cues, overlays and zooms are stored in OUTPUT time; when the segments change they
 *   are remapped through source time with `remapComposition` (the server does the same when only `segments` are
 *   PATCHed). Shared cases: backend/tests/fixtures/timeline_cases.json.
 *
 * ```
 * offsets o_i = Σ_{k<i} (end_k - start_k);  total = Σ d_i
 * out→src(t): i = last with o_i ≤ t (t = total → last segment); src = start_i + (t - o_i)
 * src→out(s, segs): first i (in order) with start_i ≤ s < end_i → o_i + (s - start_i); none → null (drop)
 * remap [a, b] (old → new):
 *   a' = src→out(out→src_old(a), new); null → drop
 *   b' = min(a' + (b - a), output end of the new segment containing a');  b' - a' < 0.2 → drop
 *   overlays kind="hook" with a == 0 stay anchored at 0 (duration kept, clipped to the new total)
 *   cues with words: every word is remapped as a point (its start) keeping its duration, clamped to the end of
 *   the new segment containing it; unmappable words are dropped; cue = [min start, max end] of the remaining
 *   words (text = remaining words joined by spaces when some were dropped). Cues without words: intervals.
 *   Keyframes: t remapped as a point; none left → one keyframe at t=0 with the x,y of the first (by t) original
 *   keyframe. Everything sorted (cue ids renumbered 1..n) and rounded to 1e-3 (Math.round semantics).
 * ```
 * Comparisons are exact (the drop threshold has a 1e-6 tolerance), so the same IEEE-754 operations in the same
 * order give bit-identical results in Python and JavaScript.
 */
import type {
  CropKeyframe,
  SourceRangeMap,
  ReframePlan,
  SubtitleCue,
  SubtitleTrack,
  SubtitleWord,
  TextOverlay,
  ZoomEvent,
} from "@/lib/api/types";

/** Minimum length (s) of a remapped element; shorter ones are dropped. */
export const MIN_REMAP_S = 0.2;
const DROP_EPS = 1e-6;

/** Anything with a source-time range (ClipSegment, RenderSegment…). */
export interface SegmentSpan {
  start: number;
  end: number;
}

/** Round to 1e-3: floor(v·1000 + 0.5) / 1000 (backend `timeline.r3`). */
export function r3(v: number): number {
  return Math.floor(v * 1000 + 0.5) / 1000;
}

// --------------------------------------------------------------------------- offsets
/** Output offset of every segment: o_i = Σ_{k<i} (end_k − start_k). */
export function segmentOffsets(segs: readonly SegmentSpan[]): number[] {
  const out: number[] = [];
  let acc = 0;
  for (const s of segs) {
    out.push(acc);
    acc += s.end - s.start;
  }
  return out;
}

/** Output duration: Σ (end_i − start_i). */
export function totalDuration(segs: readonly SegmentSpan[]): number {
  let acc = 0;
  for (const s of segs) acc += s.end - s.start;
  return acc;
}

// --------------------------------------------------------------------------- conversions
/** Index of the segment playing at output time t: the last i with o_i ≤ t (0 when t < 0). -1 without segments. */
export function segmentIndexAt(t: number, segs: readonly SegmentSpan[], offsets: readonly number[] = segmentOffsets(segs)): number {
  if (segs.length === 0) return -1;
  let idx = 0;
  for (let i = 0; i < offsets.length; i++) {
    if (offsets[i] <= t) idx = i;
    else break;
  }
  return idx;
}

/** Output time → source time (§16.2 out→src). t = total maps to the end of the last segment. */
export function outToSrc(t: number, segs: readonly SegmentSpan[], offsets: readonly number[] = segmentOffsets(segs)): number {
  const i = segmentIndexAt(t, segs, offsets);
  if (i < 0) return t;
  return segs[i].start + (t - offsets[i]);
}

/** Source time → output time: first segment (in order) with start ≤ s < end; null when none contains s. */
export function srcToOut(s: number, segs: readonly SegmentSpan[], offsets: readonly number[] = segmentOffsets(segs)): number | null {
  const hit = srcToOutIndex(s, segs, offsets);
  return hit ? hit.t : null;
}

/** Like `srcToOut` but also returns the index of the containing segment. */
export function srcToOutIndex(
  s: number,
  segs: readonly SegmentSpan[],
  offsets: readonly number[] = segmentOffsets(segs),
): { t: number; index: number } | null {
  for (let i = 0; i < segs.length; i++) {
    const seg = segs[i];
    if (seg.start <= s && s < seg.end) return { t: offsets[i] + (s - seg.start), index: i };
  }
  return null;
}

// --------------------------------------------------------------------------- remapping
/** Precomputed old/new segment maps for remapping many elements. */
export interface Remapper {
  /** old output time → new output time (point) + output end of its new segment; null when no longer kept */
  point: (t: number) => { t: number; index: number; segEnd: number } | null;
  /** remap an element [a, b]; null when dropped */
  span: (a: number, b: number) => [number, number] | null;
  oldSegs: readonly SegmentSpan[];
  newSegs: readonly SegmentSpan[];
  newOffsets: readonly number[];
  newTotal: number;
}

export function makeRemapper(oldSegs: readonly SegmentSpan[], newSegs: readonly SegmentSpan[]): Remapper {
  const oldOffsets = segmentOffsets(oldSegs);
  const newOffsets = segmentOffsets(newSegs);
  const newTotal = totalDuration(newSegs);
  const point = (t: number) => {
    if (oldSegs.length === 0) return null;
    const hit = srcToOutIndex(outToSrc(t, oldSegs, oldOffsets), newSegs, newOffsets);
    if (!hit) return null;
    const seg = newSegs[hit.index];
    return { ...hit, segEnd: newOffsets[hit.index] + (seg.end - seg.start) };
  };
  const span = (a: number, b: number): [number, number] | null => {
    const hit = point(a);
    if (!hit) return null;
    const a2 = hit.t;
    const b2 = Math.min(a2 + (b - a), hit.segEnd);
    if (b2 - a2 < MIN_REMAP_S - DROP_EPS) return null;
    return [r3(a2), r3(b2)];
  };
  return { point, span, oldSegs, newSegs, newOffsets, newTotal };
}

/** Remap one element [a, b] from the old to the new segments (null → drop). */
export function remapSpan(
  a: number,
  b: number,
  oldSegs: readonly SegmentSpan[],
  newSegs: readonly SegmentSpan[],
): [number, number] | null {
  return makeRemapper(oldSegs, newSegs).span(a, b);
}

const byStart = <T extends { start: number }>(a: T, b: T) => a.start - b.start;

export function remapOverlays(overlays: readonly TextOverlay[], m: Remapper): TextOverlay[] {
  const out: TextOverlay[] = [];
  for (const o of overlays) {
    if (o.kind === "hook" && o.start === 0) {
      const end = Math.min(o.end - o.start, m.newTotal);
      if (end > 0) out.push({ ...o, start: 0, end: r3(end) });
      continue;
    }
    const r = m.span(o.start, o.end);
    if (r) out.push({ ...o, start: r[0], end: r[1] });
  }
  return out.sort(byStart);
}

export function remapZooms(zooms: readonly ZoomEvent[], m: Remapper): ZoomEvent[] {
  const out: ZoomEvent[] = [];
  for (const z of zooms) {
    const r = m.span(z.start, z.end);
    if (r) out.push({ ...z, start: r[0], end: r[1] });
  }
  return out.sort(byStart);
}

export function remapCue(cue: SubtitleCue, m: Remapper): SubtitleCue | null {
  if (cue.words.length === 0) {
    const r = m.span(cue.start, cue.end);
    return r ? { ...cue, start: r[0], end: r[1], words: [] } : null;
  }
  const words: SubtitleWord[] = [];
  for (const w of cue.words) {
    const hit = m.point(w.start);
    if (!hit) continue;
    const we = Math.min(hit.t + Math.max(0, w.end - w.start), hit.segEnd);
    words.push({ ...w, start: r3(hit.t), end: r3(we) });
  }
  if (words.length === 0) return null;
  words.sort(byStart);
  const start = Math.min(...words.map((w) => w.start));
  const end = Math.max(...words.map((w) => w.end));
  if (end <= start) return null;
  const text = words.length === cue.words.length ? cue.text : words.map((w) => w.text).join(" ");
  return { ...cue, start, end, text, words };
}

/** Remap every cue; the result is sorted by (start, end) and ids are renumbered 1..n. */
export function remapTrack(track: SubtitleTrack, m: Remapper): SubtitleTrack {
  const cues: SubtitleCue[] = [];
  for (const c of track.cues) {
    const r = remapCue(c, m);
    if (r) cues.push(r);
  }
  cues.sort((a, b) => a.start - b.start || a.end - b.end);
  return { ...track, cues: cues.map((c, i) => ({ ...c, id: i + 1 })) };
}

export function remapKeyframes(keyframes: readonly CropKeyframe[], m: Remapper): CropKeyframe[] {
  if (keyframes.length === 0) return [];
  const out: CropKeyframe[] = [];
  for (const k of keyframes) {
    const hit = m.point(k.t);
    if (hit) out.push({ ...k, t: r3(hit.t) });
  }
  if (out.length === 0) {
    let first = keyframes[0];
    for (const k of keyframes) if (k.t < first.t) first = k;
    return [{ t: 0, x: first.x, y: first.y }];
  }
  return out.sort((a, b) => a.t - b.t);
}

export interface CompositionTracks {
  reframe: ReframePlan;
  subtitle_track: SubtitleTrack | null;
  overlays: TextOverlay[];
  zooms: ZoomEvent[];
}

/** Remap every output-time track of a clip from the old to the new segments (§16.2). */
export function remapComposition(
  tracks: CompositionTracks,
  oldSegs: readonly SegmentSpan[],
  newSegs: readonly SegmentSpan[],
): CompositionTracks {
  const m = makeRemapper(oldSegs, newSegs);
  return {
    reframe: { ...tracks.reframe, keyframes: remapKeyframes(tracks.reframe.keyframes, m) },
    subtitle_track: tracks.subtitle_track ? remapTrack(tracks.subtitle_track, m) : null,
    overlays: remapOverlays(tracks.overlays, m),
    zooms: remapZooms(tracks.zooms, m),
  };
}

// --------------------------------------------------------------------------- work ↔ original time
/** Original-video time of work time t (identity without source ranges; backend `work_to_original`). */
export function workToOriginal(t: number, ranges: readonly SourceRangeMap[]): number {
  if (ranges.length === 0) return t;
  const pieces = [...ranges].sort((a, b) => a.work_start - b.work_start);
  let piece = pieces[0];
  for (const p of pieces) if (p.work_start <= t) piece = p;
  return piece.orig_start + (t - piece.work_start);
}
