import { describe, expect, it } from "vitest";

import type { ClipSegment } from "@/lib/api/types";

import { glitchJitter, punchesOf, transitionCuts, transitionFxAt } from "../transitions";

const seg = (start: number, end: number, type: ClipSegment["transition_in"]["type"], duration = 0.4): ClipSegment => ({
  id: `s${start}`,
  start,
  end,
  transition_in: { type, duration },
});

describe("preview transitions", () => {
  const segs = [seg(0, 5, "fade_black"), seg(10, 12, "fade_black"), seg(20, 23, "zoom_punch"), seg(30, 31, "none"), seg(40, 41, "glitch")];
  const cuts = transitionCuts(segs);

  it("one cut per segment boundary with a transition (first segment ignored)", () => {
    expect(cuts).toEqual([
      { c: 5, d: 0.4, type: "fade_black" },
      { c: 7, d: 0.4, type: "zoom_punch" },
      { c: 11, d: 0.4, type: "glitch" },
    ]);
    expect(punchesOf(cuts)).toEqual([{ c: 7, d: 0.4 }]);
  });

  it("fade to black peaks at the cut and dips the audio", () => {
    expect(transitionFxAt(cuts, 4.7).black).toBe(0);
    expect(transitionFxAt(cuts, 4.9).black).toBeCloseTo(0.5);
    const at = transitionFxAt(cuts, 5);
    expect(at.black).toBe(1);
    expect(at.gain).toBe(0);
    expect(transitionFxAt(cuts, 5.3)).toMatchObject({ black: 0, gain: 1 });
  });

  it("glitch only around its cut; jitter is bounded", () => {
    expect(transitionFxAt(cuts, 11.1).glitch).toBe(1);
    expect(transitionFxAt(cuts, 11.3).glitch).toBe(0);
    for (let t = 0; t < 2; t += 0.013) {
      const j = glitchJitter(t);
      expect(j).toBeGreaterThanOrEqual(-1);
      expect(j).toBeLessThanOrEqual(1);
    }
  });
});
