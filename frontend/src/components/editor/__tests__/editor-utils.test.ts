import { describe, expect, it } from "vitest";

import type { SubtitleCue, SubtitleTrack } from "@/lib/api/types";
import { interpolateCenter } from "@/lib/geometry";

import {
  cueTimeError,
  editCueText,
  mergeCues,
  newCueAt,
  retimeCue,
  rulerStep,
  shiftKeyframes,
  shiftTrack,
  snapTime,
  splitCue,
  upsertKeyframe,
} from "../editor-utils";

const cue = (id: number, start: number, end: number, text: string, timed = true): SubtitleCue => {
  const toks = text.split(" ");
  const d = (end - start) / toks.length;
  return {
    id,
    start,
    end,
    text,
    words: timed ? toks.map((t, i) => ({ start: start + i * d, end: start + (i + 1) * d, text: t })) : [],
  };
};

describe("re-anchoring when the in point moves", () => {
  it("shifts keyframes and preserves the path at 0", () => {
    const kfs = [
      { t: 0, x: 0.2, y: 0.5 },
      { t: 4, x: 0.6, y: 0.5 },
    ];
    // start moved 2 s later → keyframes move 2 s earlier
    const shifted = shiftKeyframes(kfs, -2);
    expect(shifted[0]).toEqual({ t: 0, x: 0.4, y: 0.5 });
    expect(shifted[1]).toEqual({ t: 2, x: 0.6, y: 0.5 });
    // same source frame keeps the same center
    expect(interpolateCenter(shifted, 1).cx).toBeCloseTo(interpolateCenter(kfs, 3).cx, 6);
    expect(shiftKeyframes(kfs, 1.5).map((k) => k.t)).toEqual([1.5, 5.5]);
  });

  it("shifts and clips subtitle cues", () => {
    const track: SubtitleTrack = {
      language: "en",
      translated_from: null,
      edited: true,
      cues: [cue(1, 0, 1, "a b"), cue(2, 1.5, 3, "c d"), cue(3, 9, 10, "e")],
    };
    const out = shiftTrack(track, -1, 8);
    expect(out.cues.map((c) => [c.id, c.start, c.end])).toEqual([[2, 0.5, 2]]);
    expect(out.cues[0].words).toHaveLength(2);
  });
});

describe("cue operations", () => {
  it("retimes words proportionally", () => {
    const c = retimeCue(cue(1, 0, 2, "a b"), 1, 2);
    expect(c.words.map((w) => [w.start, w.end])).toEqual([
      [1, 1.5],
      [1.5, 2],
    ]);
  });

  it("keeps word timing only when the word count matches", () => {
    expect(editCueText(cue(1, 0, 2, "a b"), "x y").words.map((w) => w.text)).toEqual(["x", "y"]);
    expect(editCueText(cue(1, 0, 2, "a b"), "x y z").words).toEqual([]);
  });

  it("splits on word boundaries and merges back", () => {
    const c = cue(1, 0, 3, "one two three");
    const parts = splitCue(c, 1.6, 7);
    expect(parts).not.toBeNull();
    const [a, b] = parts as [SubtitleCue, SubtitleCue];
    expect(a.text).toBe("one two");
    expect(b).toMatchObject({ id: 7, text: "three", start: 2, end: 3 });
    const m = mergeCues(a, b);
    expect(m).toMatchObject({ id: 1, start: 0, end: 3, text: "one two three" });
    expect(m.words).toHaveLength(3);
    expect(splitCue(cue(2, 0, 1, "solo", false), 0.5, 3)).toBeNull();
    expect(splitCue(cue(2, 0, 1, "two words", false), 0.5, 3)?.map((x) => x.text)).toEqual(["two", "words"]);
  });

  it("validates cue times and finds room for new cues", () => {
    const cues = [cue(1, 0, 1, "a"), cue(2, 2, 3, "b")];
    expect(cueTimeError(cues, 1, 0, 0.05, 10)).toMatch(/at least/);
    expect(cueTimeError(cues, 1, 0, 2.5, 10)).toMatch(/Overlaps/);
    expect(cueTimeError(cues, 1, 0, 1.9, 10)).toBeNull();
    expect(cueTimeError(cues, 2, 2, 11, 10)).toMatch(/within the clip/);
    expect(newCueAt(cues, 1.2, 10)).toMatchObject({ id: 3, start: 1.2, end: 2 });
    expect(newCueAt(cues, 0.5, 10)).toBeNull();
  });
});

describe("keyframes, snapping and ruler", () => {
  it("edits a keyframe near the playhead or inserts one", () => {
    const kfs = [{ t: 0, x: 0.5, y: 0.5 }];
    expect(upsertKeyframe(kfs, 0.03, 0.2, 0.4)).toEqual([{ t: 0, x: 0.2, y: 0.4 }]);
    expect(upsertKeyframe(kfs, 2, 0.2, 0.4).map((k) => k.t)).toEqual([0, 2]);
  });

  it("snaps to the nearest candidate within the threshold", () => {
    const c = [1, 2, 5];
    expect(snapTime(2.08, c, 0.1)).toBe(2);
    expect(snapTime(3, c, 0.1)).toBeNull();
    expect(snapTime(4.95, c, 0.1)).toBe(5);
  });

  it("picks readable ruler steps", () => {
    expect(rulerStep(100)).toBe(1);
    expect(rulerStep(10)).toBe(10);
    expect(rulerStep(1000)).toBe(0.1);
  });
});
