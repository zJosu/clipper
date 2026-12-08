/**
 * Pure helpers of the composition timeline: view (scroll/zoom) math and mapping of source-time data (transcript
 * words, scene cuts, waveform) onto the output timeline. Unit-tested in __tests__/timeline-utils.test.ts.
 */
import { segmentOffsets, type SegmentSpan } from "@/lib/timeline";

import { lowerBound } from "../editor-utils";

export const MAX_PPS = 400;

export interface View {
  start: number;
  /** pixels per second */
  pps: number;
}

/** Extra room after the end of the clip so its last edge stays reachable. */
export function viewDomain(total: number): number {
  return total + Math.max(0.5, total * 0.04);
}

export function clampView(v: View, width: number, total: number): View {
  const domain = viewDomain(total);
  const minPps = width > 0 && domain > 0 ? width / domain : 0.01;
  const pps = Math.min(MAX_PPS, Math.max(minPps, v.pps));
  const maxStart = Math.max(0, domain - width / pps);
  return { pps, start: Math.min(maxStart, Math.max(0, v.start)) };
}

export function fitView(width: number, total: number): View {
  return clampView({ start: 0, pps: width / viewDomain(total) }, width, total);
}

export interface MappedSpan {
  /** output time */
  start: number;
  end: number;
  /** segment index */
  seg: number;
}

/**
 * Source-time points → output times (one per segment occurrence; points outside every segment are dropped).
 * `sorted` must be ascending. Result is sorted.
 */
export function mapSourcePoints(sorted: readonly number[], segs: readonly SegmentSpan[]): number[] {
  const offsets = segmentOffsets(segs);
  const out: number[] = [];
  segs.forEach((s, i) => {
    for (let k = lowerBound(sorted, s.start); k < sorted.length && sorted[k] < s.end; k++) {
      out.push(offsets[i] + (sorted[k] - s.start));
    }
  });
  return out.sort((a, b) => a - b);
}

/**
 * Source-time items [start, end] → output spans: an item appears in every segment containing its start; its end is
 * clipped to that segment.
 */
export function mapSourceSpans<T extends { start: number; end: number }>(
  items: readonly T[],
  starts: readonly number[],
  segs: readonly SegmentSpan[],
): Array<MappedSpan & { item: T }> {
  const offsets = segmentOffsets(segs);
  const out: Array<MappedSpan & { item: T }> = [];
  segs.forEach((s, i) => {
    for (let k = lowerBound(starts, s.start); k < items.length && starts[k] < s.end; k++) {
      const it = items[k];
      const a = offsets[i] + (it.start - s.start);
      const b = offsets[i] + (Math.min(it.end, s.end) - s.start);
      out.push({ start: a, end: Math.max(a, b), seg: i, item: it });
    }
  });
  return out.sort((x, y) => x.start - y.start);
}

/** Nearest candidate to t within threshold among several sorted lists / single values. */
export function nearestSnap(t: number, threshold: number, sortedLists: ReadonlyArray<readonly number[]>, extra: readonly number[] = []): number | null {
  let best: number | null = null;
  const consider = (v: number) => {
    const d = Math.abs(v - t);
    if (d <= threshold && (best === null || d < Math.abs(best - t))) best = v;
  };
  for (const list of sortedLists) {
    const i = lowerBound(list, t);
    if (i > 0) consider(list[i - 1]);
    if (i < list.length) consider(list[i]);
  }
  for (const v of extra) consider(v);
  return best;
}
