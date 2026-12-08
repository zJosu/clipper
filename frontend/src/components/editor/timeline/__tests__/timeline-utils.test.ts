import { describe, expect, it } from "vitest";

import { clampView, fitView, mapSourcePoints, mapSourceSpans, MAX_PPS, nearestSnap, viewDomain } from "../timeline-utils";

describe("timeline view", () => {
  it("fit shows the whole clip plus a margin", () => {
    const v = fitView(1000, 50);
    expect(v.start).toBe(0);
    expect(v.pps * viewDomain(50)).toBeCloseTo(1000);
  });

  it("clamp limits zoom and scroll", () => {
    expect(clampView({ start: 0, pps: 9999 }, 1000, 50).pps).toBe(MAX_PPS);
    expect(clampView({ start: 0, pps: 0.001 }, 1000, 50).pps).toBeCloseTo(1000 / viewDomain(50));
    const v = clampView({ start: 999, pps: 100 }, 1000, 50);
    expect(v.start).toBeCloseTo(viewDomain(50) - 10);
    expect(clampView({ start: -5, pps: 100 }, 1000, 50).start).toBe(0);
  });
});

describe("source → output mapping", () => {
  const segs = [
    { start: 10, end: 20 },
    { start: 0, end: 12 },
  ];

  it("points appear once per segment containing them", () => {
    expect(mapSourcePoints([5, 11, 15, 30], segs)).toEqual([1, 5, 15, 21]);
  });

  it("spans are clipped to the segment", () => {
    const items = [
      { start: 9, end: 11 },
      { start: 11, end: 13 },
    ];
    const out = mapSourceSpans(items, items.map((i) => i.start), segs);
    expect(out.map((o) => [o.start, o.end, o.seg])).toEqual([
      [1, 3, 0],
      [19, 21, 1],
      [21, 22, 1],
    ]);
  });

  it("snap picks the nearest candidate within the threshold", () => {
    expect(nearestSnap(5.04, 0.1, [[1, 5, 9]], [5.1])).toBe(5);
    expect(nearestSnap(5.09, 0.1, [[1, 5, 9]], [5.1])).toBe(5.1);
    expect(nearestSnap(7, 0.1, [[1, 5, 9]])).toBeNull();
  });
});
