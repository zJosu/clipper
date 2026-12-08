/**
 * Pure operations on a clip's composition (segments in source time; overlays/zooms in output time).
 * The timeline, shortcuts and inspector call these and then remap the dependent tracks with lib/timeline.ts.
 * Unit-tested in __tests__/composition.test.ts.
 */
import type {
  ClipSegment,
  OverlayStyle,
  TextOverlay,
  Transcript,
  Transition,
  TransitionType,
  ZoomEvent,
} from "@/lib/api/types";
import { r3, segmentIndexAt, segmentOffsets, totalDuration, type SegmentSpan } from "@/lib/timeline";

/** ClipSegment validator: segments last at least 0.2 s. */
export const MIN_SEGMENT_S = 0.2;
/** Gap between words (s) treated as a silence by "Remove silences" (transcript based). */
export const SILENCE_GAP_S = 0.6;
/** Speech kept around each silence cut (s), so word onsets/tails are not clipped. */
export const SILENCE_PAD_S = 0.12;
/** Minimum length of overlays / zooms created or resized in the editor (= remap drop threshold). */
export const MIN_ITEM_S = 0.2;

export const NO_TRANSITION: Transition = { type: "none", duration: 0.3 };

export const TRANSITION_LABELS: Record<TransitionType, string> = {
  none: "Cut",
  fade_black: "Fade to black",
  flash_white: "White flash",
  zoom_punch: "Zoom punch",
  blur: "Blur",
  glitch: "Glitch",
};

export const TRANSITION_TYPES: TransitionType[] = ["none", "fade_black", "flash_white", "zoom_punch", "blur", "glitch"];

// --------------------------------------------------------------------------- ids
let idCounter = 0;

/** Short unique id (≤ 40 chars, ClipSegment / TextOverlay / ZoomEvent ids). */
export function newId(prefix: string, existing: Iterable<{ id: string }> = []): string {
  const taken = new Set([...existing].map((x) => x.id));
  for (;;) {
    idCounter = (idCounter + 1) % 1_000_000;
    const rand = Math.floor(Math.random() * 36 ** 5)
      .toString(36)
      .padStart(5, "0");
    const id = `${prefix}${rand}${idCounter.toString(36)}`;
    if (!taken.has(id)) return id;
  }
}

// --------------------------------------------------------------------------- segment queries
export interface SegmentLayout {
  offsets: number[];
  total: number;
}

export function layoutOf(segs: readonly SegmentSpan[]): SegmentLayout {
  return { offsets: segmentOffsets(segs), total: totalDuration(segs) };
}

/** Index of the segment under output time t (the next one exactly at a boundary). */
export function segmentAt(segs: readonly SegmentSpan[], t: number): number {
  return segmentIndexAt(Math.min(Math.max(0, t), totalDuration(segs)), segs);
}

// --------------------------------------------------------------------------- segment edits
/**
 * Split the segment under output time t into two (the second one starts with a plain cut). Null when the split
 * point is closer than MIN_SEGMENT_S to an edge of that segment.
 */
export function splitSegments(segs: readonly ClipSegment[], t: number): ClipSegment[] | null {
  if (segs.length === 0) return null;
  const { offsets } = layoutOf(segs);
  const i = segmentAt(segs, t);
  const seg = segs[i];
  const src = r3(seg.start + (t - offsets[i]));
  if (src - seg.start < MIN_SEGMENT_S - 1e-9 || seg.end - src < MIN_SEGMENT_S - 1e-9) return null;
  const a: ClipSegment = { ...seg, end: src };
  const b: ClipSegment = { id: newId("s", segs), start: src, end: seg.end, transition_in: { ...NO_TRANSITION } };
  return [...segs.slice(0, i), a, b, ...segs.slice(i + 1)];
}

/** Remove segment `index` (ripple: the next ones move earlier). Null when it is the only segment. */
export function deleteSegment(segs: readonly ClipSegment[], index: number): ClipSegment[] | null {
  if (segs.length <= 1 || index < 0 || index >= segs.length) return null;
  return segs.filter((_, i) => i !== index);
}

/** Move segment `from` so it ends up at position `to` (in the resulting order). */
export function moveSegment(segs: readonly ClipSegment[], from: number, to: number): ClipSegment[] | null {
  if (from < 0 || from >= segs.length) return null;
  const target = Math.max(0, Math.min(segs.length - 1, to));
  if (target === from) return null;
  const next = [...segs];
  const [moved] = next.splice(from, 1);
  next.splice(target, 0, moved);
  return next;
}

/**
 * Position (0…n) where a dragged segment lands when dropped at output time `t`, given the layout WITHOUT it:
 * before the first remaining segment whose midpoint is after t.
 */
export function dropIndex(segs: readonly SegmentSpan[], dragged: number, t: number): number {
  const rest = segs.filter((_, i) => i !== dragged);
  const { offsets } = layoutOf(rest);
  for (let i = 0; i < rest.length; i++) {
    const mid = offsets[i] + (rest[i].end - rest[i].start) / 2;
    if (t < mid) return i;
  }
  return rest.length;
}

/** Trim one edge of a segment (source time), clamped to [0, sourceDuration] and MIN_SEGMENT_S. */
export function trimSegment(
  segs: readonly ClipSegment[],
  index: number,
  edge: "start" | "end",
  value: number,
  sourceDuration: number,
): ClipSegment[] {
  const seg = segs[index];
  if (!seg) return [...segs];
  let next: ClipSegment;
  if (edge === "start") {
    next = { ...seg, start: r3(Math.min(seg.end - MIN_SEGMENT_S, Math.max(0, value))) };
  } else {
    next = { ...seg, end: r3(Math.max(seg.start + MIN_SEGMENT_S, Math.min(sourceDuration, value))) };
  }
  return segs.map((s, i) => (i === index ? next : s));
}

/**
 * Insert a new source range after segment `afterIndex` (null → at the end). The range is clamped to the source;
 * null when it is shorter than MIN_SEGMENT_S.
 */
export function insertSegment(
  segs: readonly ClipSegment[],
  range: { start: number; end: number },
  afterIndex: number | null,
  sourceDuration: number,
  transition: Transition = NO_TRANSITION,
): { segments: ClipSegment[]; index: number } | null {
  const start = r3(Math.max(0, Math.min(range.start, range.end)));
  const end = r3(Math.min(sourceDuration, Math.max(range.start, range.end)));
  if (end - start < MIN_SEGMENT_S) return null;
  const seg: ClipSegment = { id: newId("s", segs), start, end, transition_in: { ...transition } };
  const at = afterIndex === null ? segs.length : Math.max(0, Math.min(segs.length, afterIndex + 1));
  return { segments: [...segs.slice(0, at), seg, ...segs.slice(at)], index: at };
}

export function setTransition(segs: readonly ClipSegment[], index: number, transition: Transition): ClipSegment[] {
  return segs.map((s, i) => (i === index ? { ...s, transition_in: { ...transition } } : s));
}

// --------------------------------------------------------------------------- silences
export interface TimedWord {
  start: number;
  end: number;
}

/** Transcript words (source time, sorted, non-empty text). */
export function transcriptWords(transcript: Transcript | undefined | null): TimedWord[] {
  const out: TimedWord[] = [];
  for (const seg of transcript?.segments ?? []) {
    for (const w of seg.words) {
      if (w.text.trim() && w.end >= w.start) out.push({ start: w.start, end: w.end });
    }
  }
  return out.sort((a, b) => a.start - b.start);
}

/**
 * "Remove silences" from the transcript: inside each segment, every pause between words (or between a segment
 * edge and its first/last word) of at least `minGap` seconds is cut, keeping `pad` seconds of air on each side.
 * The first piece of a segment keeps its transition; the others start with a plain cut. Segments without any word
 * are kept unchanged (no speech information → nothing is removed). Returns null when nothing changes.
 */
export function removeSilences(
  segs: readonly ClipSegment[],
  words: readonly TimedWord[],
  minGap = SILENCE_GAP_S,
  pad = SILENCE_PAD_S,
): ClipSegment[] | null {
  const out: ClipSegment[] = [];
  let changed = false;
  const taken: Array<{ id: string }> = [...segs];
  for (const seg of segs) {
    const inside = words.filter((w) => w.end > seg.start && w.start < seg.end);
    if (inside.length === 0) {
      out.push(seg);
      continue;
    }
    // speech islands: merge words separated by less than minGap
    const islands: Array<[number, number]> = [];
    for (const w of inside) {
      const a = Math.max(seg.start, w.start);
      const b = Math.min(seg.end, w.end);
      const last = islands[islands.length - 1];
      if (last && a - last[1] < minGap) last[1] = Math.max(last[1], b);
      else islands.push([a, b]);
    }
    const pieces: Array<[number, number]> = [];
    for (const [i, [a, b]] of islands.entries()) {
      // leading / trailing silence shorter than minGap stays
      const lo = i === 0 && a - seg.start < minGap ? seg.start : Math.max(seg.start, a - pad);
      const hi = i === islands.length - 1 && seg.end - b < minGap ? seg.end : Math.min(seg.end, b + pad);
      const prev = pieces[pieces.length - 1];
      if (prev && lo <= prev[1]) prev[1] = Math.max(prev[1], hi);
      else pieces.push([lo, hi]);
    }
    const kept = pieces.filter(([a, b]) => b - a >= MIN_SEGMENT_S);
    if (kept.length === 0) {
      out.push(seg);
      continue;
    }
    if (kept.length === 1 && Math.abs(kept[0][0] - seg.start) < 1e-6 && Math.abs(kept[0][1] - seg.end) < 1e-6) {
      out.push(seg);
      continue;
    }
    changed = true;
    kept.forEach(([a, b], i) => {
      if (i === 0) {
        out.push({ ...seg, start: r3(a), end: r3(b) });
      } else {
        const piece: ClipSegment = { id: newId("s", taken), start: r3(a), end: r3(b), transition_in: { ...NO_TRANSITION } };
        taken.push(piece);
        out.push(piece);
      }
    });
  }
  return changed ? out : null;
}

// --------------------------------------------------------------------------- timed items (overlays, zooms)
/** Move an item to start at `start` keeping its length, inside [0, total]. */
export function moveItem<T extends { start: number; end: number }>(item: T, start: number, total: number): T {
  const len = item.end - item.start;
  const s = Math.max(0, Math.min(total - len, start));
  return { ...item, start: r3(Math.max(0, s)), end: r3(Math.max(0, s) + Math.min(len, total)) };
}

/** Resize one edge of an item inside [0, total] keeping at least MIN_ITEM_S. */
export function resizeItem<T extends { start: number; end: number }>(item: T, edge: "start" | "end", value: number, total: number): T {
  if (edge === "start") return { ...item, start: r3(Math.min(item.end - MIN_ITEM_S, Math.max(0, value))) };
  return { ...item, end: r3(Math.max(item.start + MIN_ITEM_S, Math.min(total, value))) };
}

/** New zoom at output time t (default 1.25×, 1.5 s), clamped to the clip. Null when the clip is too short. */
export function newZoomAt(
  zooms: readonly ZoomEvent[],
  t: number,
  total: number,
  opts: Partial<Pick<ZoomEvent, "scale" | "x" | "y" | "ease">> & { length?: number } = {},
): ZoomEvent | null {
  const length = opts.length ?? 1.5;
  if (total < MIN_ITEM_S) return null;
  const start = Math.max(0, Math.min(t, total - Math.min(length, total)));
  const end = Math.min(total, start + length);
  if (end - start < MIN_ITEM_S) return null;
  return {
    id: newId("z", zooms),
    start: r3(start),
    end: r3(end),
    scale: opts.scale ?? 1.25,
    x: opts.x ?? 0.5,
    y: opts.y ?? 0.45,
    ease: opts.ease ?? 0.25,
    origin: "user",
  };
}

/** New text overlay of `kind` at output time t with `style`. */
export function newOverlayAt(
  overlays: readonly TextOverlay[],
  kind: TextOverlay["kind"],
  text: string,
  t: number,
  total: number,
  style: OverlayStyle,
  length = 3,
  pos: { x: number; y: number } = { x: 0.5, y: kind === "cta" ? 0.62 : 0.2 },
): TextOverlay | null {
  if (total < MIN_ITEM_S) return null;
  const start = kind === "hook" ? 0 : Math.max(0, Math.min(t, total - Math.min(length, total)));
  const end = Math.min(total, start + length);
  if (end - start < MIN_ITEM_S) return null;
  return {
    id: newId("t", overlays),
    kind,
    text,
    start: r3(start),
    end: r3(end),
    x: pos.x,
    y: pos.y,
    style: { ...style },
    animation: kind === "hook" ? "pop" : "fade",
    origin: "user",
  };
}

/**
 * Add accepted AI zoom suggestions (origin "ai", fresh ids). Previous AI zooms overlapping an accepted one are
 * replaced; zooms placed by the user are always kept, and a suggestion overlapping one of them is skipped (a second
 * zoom on the same moment would be redundant — the larger scale wins anyway).
 */
export function mergeAiZooms(current: readonly ZoomEvent[], accepted: readonly ZoomEvent[]): { zooms: ZoomEvent[]; added: number } {
  const overlaps = (a: ZoomEvent, b: ZoomEvent) => a.start < b.end && b.start < a.end;
  const user = current.filter((z) => z.origin !== "ai");
  const usable = accepted.filter((s) => !user.some((u) => overlaps(u, s)));
  const kept = current.filter((z) => z.origin !== "ai" || !usable.some((s) => overlaps(s, z)));
  const fresh: ZoomEvent[] = [];
  for (const z of usable) fresh.push({ ...z, id: newId("z", [...current, ...fresh]), origin: "ai" });
  return { zooms: [...kept, ...fresh].sort((a, b) => a.start - b.start), added: fresh.length };
}
