import { describe, expect, it } from "vitest";

import type { ClipSegment, ZoomEvent } from "@/lib/api/types";
import { totalDuration } from "@/lib/timeline";

import {
  deleteSegment,
  dropIndex,
  insertSegment,
  mergeAiZooms,
  moveItem,
  moveSegment,
  newOverlayAt,
  newZoomAt,
  removeSilences,
  resizeItem,
  segmentAt,
  setTransition,
  splitSegments,
  transcriptWords,
  trimSegment,
} from "../composition";
import { DEFAULT_OVERLAY_STYLE } from "../overlay-presets";

const seg = (id: string, start: number, end: number, type: ClipSegment["transition_in"]["type"] = "none"): ClipSegment => ({
  id,
  start,
  end,
  transition_in: { type, duration: 0.3 },
});

const zoom = (id: string, start: number, end: number, origin: ZoomEvent["origin"]): ZoomEvent => ({
  id,
  start,
  end,
  scale: 1.3,
  x: 0.5,
  y: 0.5,
  ease: 0.2,
  origin,
});

describe("segment edits", () => {
  const segs = [seg("a", 10, 20), seg("b", 40, 45, "fade_black"), seg("c", 5, 8)];

  it("segmentAt picks the next segment at a boundary and clamps", () => {
    expect(segmentAt(segs, 0)).toBe(0);
    expect(segmentAt(segs, 10)).toBe(1);
    expect(segmentAt(segs, 99)).toBe(2);
  });

  it("split keeps the total, gives the new piece a plain cut and refuses tiny pieces", () => {
    const out = splitSegments(segs, 12)!;
    expect(out.map((s) => [s.start, s.end])).toEqual([
      [10, 20],
      [40, 42],
      [42, 45],
      [5, 8],
    ]);
    expect(out[1].id).toBe("b");
    expect(out[1].transition_in.type).toBe("fade_black");
    expect(out[2].transition_in.type).toBe("none");
    expect(new Set(out.map((s) => s.id)).size).toBe(4);
    expect(totalDuration(out)).toBe(totalDuration(segs));
    expect(splitSegments(segs, 10.1)).toBeNull();
  });

  it("delete ripples and keeps at least one segment", () => {
    expect(deleteSegment(segs, 1)!.map((s) => s.id)).toEqual(["a", "c"]);
    expect(deleteSegment([seg("a", 0, 1)], 0)).toBeNull();
  });

  it("move and drop index", () => {
    expect(moveSegment(segs, 0, 2)!.map((s) => s.id)).toEqual(["b", "c", "a"]);
    expect(moveSegment(segs, 1, 1)).toBeNull();
    // dragging "a" (layout without it: b [0,5], c [5,8])
    expect(dropIndex(segs, 0, 1)).toBe(0);
    expect(dropIndex(segs, 0, 4)).toBe(1);
    expect(dropIndex(segs, 0, 7.9)).toBe(2);
  });

  it("trim clamps to the source and the minimum length", () => {
    expect(trimSegment(segs, 0, "start", 19.95, 60)[0].start).toBe(19.8);
    expect(trimSegment(segs, 0, "start", -3, 60)[0].start).toBe(0);
    expect(trimSegment(segs, 1, "end", 99, 60)[1].end).toBe(60);
  });

  it("insert a fragment after a segment or at the end", () => {
    const r = insertSegment(segs, { start: 52, end: 50 }, 0, 60)!;
    expect(r.index).toBe(1);
    expect(r.segments[1]).toMatchObject({ start: 50, end: 52 });
    expect(insertSegment(segs, { start: 1, end: 2 }, null, 60)!.index).toBe(3);
    expect(insertSegment(segs, { start: 59.9, end: 70 }, null, 60)).toBeNull();
  });

  it("transition", () => {
    expect(setTransition(segs, 2, { type: "glitch", duration: 0.5 })[2].transition_in).toEqual({ type: "glitch", duration: 0.5 });
  });
});

describe("remove silences (transcript word gaps)", () => {
  const words = transcriptWords({
    language: "en",
    segments: [
      {
        start: 0,
        end: 10,
        text: "",
        words: [
          { start: 0.1, end: 1, text: "one" },
          { start: 1.2, end: 2, text: "two" },
          { start: 5, end: 6, text: "three" },
          { start: 6.1, end: 6.5, text: " " },
        ],
      },
    ],
  } as never);

  it("cuts pauses ≥ 0.6 s keeping 0.12 s of air", () => {
    const out = removeSilences([seg("a", 0, 8, "blur")], words)!;
    expect(out.map((s) => [s.start, s.end])).toEqual([
      [0, 2.12],
      [4.88, 6.12],
    ]);
    expect(out[0].id).toBe("a");
    expect(out[0].transition_in.type).toBe("blur");
    expect(out[1].transition_in.type).toBe("none");
  });

  it("returns null when nothing changes and keeps segments without speech", () => {
    expect(removeSilences([seg("a", 0, 2)], words)).toBeNull();
    expect(removeSilences([seg("x", 20, 30)], words)).toBeNull();
  });
});

describe("timed items", () => {
  it("move and resize stay inside the clip", () => {
    const it0 = { start: 1, end: 3 };
    expect(moveItem(it0, 9, 10)).toEqual({ start: 8, end: 10 });
    expect(moveItem(it0, -2, 10)).toEqual({ start: 0, end: 2 });
    expect(resizeItem(it0, "start", 2.95, 10)).toEqual({ start: 2.8, end: 3 });
    expect(resizeItem(it0, "end", 20, 10)).toEqual({ start: 1, end: 10 });
  });

  it("new zoom at the playhead is 1.25× for 1.5 s", () => {
    expect(newZoomAt([], 2, 10)).toMatchObject({ start: 2, end: 3.5, scale: 1.25, origin: "user" });
    expect(newZoomAt([], 9.5, 10)).toMatchObject({ start: 8.5, end: 10 });
    expect(newZoomAt([], 0, 0.1)).toBeNull();
  });

  it("a hook starts at 0; text at the playhead", () => {
    expect(newOverlayAt([], "hook", "Hi", 5, 10, DEFAULT_OVERLAY_STYLE)).toMatchObject({ start: 0, end: 3, animation: "pop" });
    expect(newOverlayAt([], "text", "x", 5, 10, DEFAULT_OVERLAY_STYLE)).toMatchObject({ start: 5, end: 8, animation: "fade" });
  });

  it("accepted AI zooms replace overlapping AI zooms, keep the user's and skip suggestions on top of them", () => {
    const { zooms: merged, added } = mergeAiZooms(
      [zoom("u", 1, 2, "user"), zoom("old", 2.5, 3, "ai"), zoom("keep", 8, 9, "ai")],
      [zoom("x", 2, 4, "user"), zoom("onUser", 1.5, 2.5, "ai")],
    );
    expect(added).toBe(1);
    expect(merged.map((z) => [z.start, z.origin])).toEqual([
      [1, "user"],
      [2, "ai"],
      [8, "ai"],
    ]);
    expect(merged.some((z) => z.id === "old")).toBe(false);
  });
});
