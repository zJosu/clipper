import { describe, expect, it } from "vitest";

import type { SourceRangeMap } from "@/lib/api/types";
import {
  addRange,
  coverage,
  formatClock,
  hasPartialSource,
  moveEdge,
  nearestFrameIndex,
  normalizeRanges,
  origToWork,
  savedPercent,
  setRange,
  subtractRange,
  toggleChapter,
  totalDuration,
  workSpanToOrig,
  workToOrig,
} from "@/lib/source-ranges";

// Two pieces: original [120, 180) and [600, 690) → work [0, 60) and [60, 150)
const MAP: SourceRangeMap[] = [
  { work_start: 0, orig_start: 120, duration: 60 },
  { work_start: 60, orig_start: 600, duration: 90 },
];

describe("workToOrig", () => {
  it("is the identity without ranges", () => {
    expect(workToOrig(42.5, [])).toBe(42.5);
    expect(workToOrig(42.5, null)).toBe(42.5);
    expect(workToOrig(42.5, undefined)).toBe(42.5);
  });

  it("maps inside each piece", () => {
    expect(workToOrig(0, MAP)).toBe(120);
    expect(workToOrig(30, MAP)).toBe(150);
    expect(workToOrig(75, MAP)).toBe(615);
    expect(workToOrig(150, MAP)).toBe(690);
  });

  it("assigns a boundary instant to the following piece", () => {
    expect(workToOrig(60, MAP)).toBe(600);
    expect(workToOrig(59.999, MAP)).toBeCloseTo(179.999, 6);
  });

  it("extrapolates outside the map from the nearest piece", () => {
    expect(workToOrig(-1, MAP)).toBe(119);
    expect(workToOrig(151, MAP)).toBe(691);
  });

  it("handles a single shifted piece", () => {
    expect(workToOrig(10, [{ work_start: 0, orig_start: 300, duration: 100 }])).toBe(310);
  });
});

describe("origToWork / hasPartialSource / workSpanToOrig", () => {
  it("inverts workToOrig inside the ranges and rejects gaps", () => {
    expect(origToWork(150, MAP)).toBe(30);
    expect(origToWork(615, MAP)).toBe(75);
    expect(origToWork(300, MAP)).toBeNull();
    expect(origToWork(12, [])).toBe(12);
  });

  it("detects partial sources", () => {
    expect(hasPartialSource([])).toBe(false);
    expect(hasPartialSource([{ work_start: 0, orig_start: 0, duration: 100 }])).toBe(false);
    expect(hasPartialSource([{ work_start: 0, orig_start: 10, duration: 100 }])).toBe(true);
    expect(hasPartialSource(MAP)).toBe(true);
  });

  it("converts clip spans", () => {
    expect(workSpanToOrig(10, 40, MAP)).toEqual({ start: 130, end: 160, crossesCut: false });
    // a clip ending exactly at the piece boundary stays in the first piece
    const atCut = workSpanToOrig(30, 60, MAP);
    expect(atCut.start).toBe(150);
    expect(atCut.end).toBeCloseTo(180, 6);
    expect(atCut.crossesCut).toBe(false);
    expect(workSpanToOrig(50, 70, MAP).crossesCut).toBe(true);
  });
});

describe("range editing", () => {
  it("normalizes: clamps, drops tiny ranges, sorts and merges", () => {
    expect(
      normalizeRanges(
        [
          { start: 50, end: 70 },
          { start: -5, end: 10 },
          { start: 65, end: 80 },
          { start: 90, end: 90.5 },
          { start: 95, end: 130 },
        ],
        120,
      ),
    ).toEqual([
      { start: 0, end: 10 },
      { start: 50, end: 80 },
      { start: 95, end: 120 },
    ]);
  });

  it("adds, subtracts and measures", () => {
    let r = addRange([], { start: 10, end: 20 }, 100);
    r = addRange(r, { start: 15, end: 30 }, 100);
    expect(r).toEqual([{ start: 10, end: 30 }]);
    r = subtractRange(r, { start: 18, end: 22 }, 100);
    expect(r).toEqual([
      { start: 10, end: 18 },
      { start: 22, end: 30 },
    ]);
    expect(totalDuration(r)).toBe(16);
    expect(coverage(r, { start: 10, end: 30 })).toBeCloseTo(0.8);
  });

  it("toggles chapters", () => {
    const ch = { title: "Intro", start: 0, end: 40 };
    let r = toggleChapter([], ch, 100);
    expect(r).toEqual([{ start: 0, end: 40 }]);
    r = toggleChapter(r, ch, 100);
    expect(r).toEqual([]);
    // partially selected → completes it
    r = toggleChapter([{ start: 10, end: 20 }], ch, 100);
    expect(r).toEqual([{ start: 0, end: 40 }]);
  });

  it("moves edges without crossing neighbours or collapsing", () => {
    const r = [
      { start: 10, end: 20 },
      { start: 30, end: 40 },
    ];
    expect(moveEdge(r, 0, "end", 35, 100)[0]).toEqual({ start: 10, end: 30 });
    expect(moveEdge(r, 1, "start", 5, 100)[1]).toEqual({ start: 20, end: 40 });
    expect(moveEdge(r, 1, "start", 45, 100)[1]).toEqual({ start: 39, end: 40 });
    expect(moveEdge(r, 1, "end", 500, 100)[1]).toEqual({ start: 30, end: 100 });
  });

  it("sets a range from numeric inputs and re-normalizes", () => {
    expect(
      setRange(
        [
          { start: 10, end: 20 },
          { start: 30, end: 40 },
        ],
        1,
        { start: 15, end: 35 },
        100,
      ),
    ).toEqual([{ start: 10, end: 35 }]);
  });
});

describe("formatting helpers", () => {
  it("formats clocks", () => {
    expect(formatClock(0)).toBe("00:00");
    expect(formatClock(65.9)).toBe("01:05");
    expect(formatClock(3725)).toBe("01:02:05");
    expect(formatClock(5, true)).toBe("00:00:05");
  });

  it("computes saved processing", () => {
    expect(savedPercent(30, 120)).toBe(75);
    expect(savedPercent(120, 120)).toBe(0);
    expect(savedPercent(10, 0)).toBe(0);
  });

  it("finds the nearest frame", () => {
    const frames = [{ t: 0 }, { t: 10 }, { t: 20 }, { t: 30 }];
    expect(nearestFrameIndex([], 5)).toBe(-1);
    expect(nearestFrameIndex(frames, 4)).toBe(0);
    expect(nearestFrameIndex(frames, 6)).toBe(1);
    expect(nearestFrameIndex(frames, 25)).toBe(2);
    expect(nearestFrameIndex(frames, 99)).toBe(3);
  });
});
