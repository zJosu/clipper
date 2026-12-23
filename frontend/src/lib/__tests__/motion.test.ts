import { describe, expect, it } from "vitest";

import type { MotionSpec } from "@/lib/api/types";
import { DEFAULT_MOTION, motionPayload, motionVisible } from "@/lib/motion";

const kw = (id: string, t: number, text = "WOW") => ({ id, t, duration: 1.2, text, emoji: null, origin: "user" as const });

describe("motion layer", () => {
  it("is visible only when enabled with something to draw", () => {
    expect(motionVisible(null)).toBe(false);
    expect(motionVisible(DEFAULT_MOTION)).toBe(true);
    expect(motionVisible({ ...DEFAULT_MOTION, enabled: false })).toBe(false);
    expect(motionVisible({ ...DEFAULT_MOTION, progress_bar: false })).toBe(false);
    expect(motionVisible({ ...DEFAULT_MOTION, progress_bar: false, cta: "  " })).toBe(false);
    expect(motionVisible({ ...DEFAULT_MOTION, progress_bar: false, cta: "Follow" })).toBe(true);
  });

  it("builds the template payload like the backend (sorted, past-the-end dropped, trimmed CTA)", () => {
    const m: MotionSpec = { ...DEFAULT_MOTION, keywords: [kw("b", 8, "B"), kw("a", 3, "A"), kw("c", 30, "LATE")], cta: " Follow " };
    const p = motionPayload(m, 20);
    expect(p.keywords.map((k) => k.text)).toEqual(["A", "B"]);
    expect(p.cta).toBe("Follow");
    expect(p.duration).toBe(20);
    expect(motionPayload({ ...m, cta: "" }, 0).duration).toBe(0.1);
  });
});
