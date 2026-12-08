/**
 * CSS approximation of the cut transitions (ARCHITECTURE §16.4) for the live preview. The FFmpeg render is the
 * reference; these values drive opacity / filter / transform of the preview layers at output time t.
 *
 * Around a cut at output time c with duration d (no overlap, durations unchanged):
 * - fade_black: black alpha rises over [c−d/2, c] and falls over [c, c+d/2]; audio dips the same way.
 * - flash_white: white alpha 0→1→0 over [c−d/2, c+d/2] (peak at c).
 * - zoom_punch: extra zoom (lib/zoom `punchFactor`) over [c, c+d].
 * - blur: blur rising to the cut and falling after, over [c−d/2, c+d/2].
 * - glitch: RGB split + horizontal jitter over [c−d/2, c+d/2].
 */
import type { ClipSegment } from "@/lib/api/types";
import { segmentOffsets } from "@/lib/timeline";
import type { Punch } from "@/lib/zoom";

/** Peak blur radius (px at 1080 px output width). */
export const BLUR_MAX_PX = 18;
/** Peak RGB split (px at 1080 px output width). */
export const GLITCH_SHIFT_PX = 14;

export interface TransitionFx {
  /** 0–1 */
  black: number;
  white: number;
  /** 0–1 blur intensity */
  blur: number;
  /** 0–1 glitch intensity */
  glitch: number;
  /** audio gain multiplier */
  gain: number;
}

export const NO_FX: TransitionFx = { black: 0, white: 0, blur: 0, glitch: 0, gain: 1 };

export interface Cut {
  c: number;
  d: number;
  type: ClipSegment["transition_in"]["type"];
}

/** Cuts with a transition (the first segment's transition_in is ignored). */
export function transitionCuts(segs: readonly ClipSegment[]): Cut[] {
  const offsets = segmentOffsets(segs);
  const out: Cut[] = [];
  for (let i = 1; i < segs.length; i++) {
    const tr = segs[i].transition_in;
    if (tr.type !== "none" && tr.duration > 0) out.push({ c: offsets[i], d: tr.duration, type: tr.type });
  }
  return out;
}

/** zoom_punch cuts as lib/zoom punches. */
export function punchesOf(cuts: readonly Cut[]): Punch[] {
  return cuts.filter((c) => c.type === "zoom_punch").map(({ c, d }) => ({ c, d }));
}

const tri = (t: number, c: number, half: number) => (half > 0 ? Math.max(0, 1 - Math.abs(t - c) / half) : 0);

export function transitionFxAt(cuts: readonly Cut[], t: number): TransitionFx {
  const fx: TransitionFx = { ...NO_FX };
  for (const { c, d, type } of cuts) {
    const half = d / 2;
    if (t < c - half - 1e-9 || t > c + d + 1e-9) continue;
    switch (type) {
      case "fade_black":
        fx.black = Math.max(fx.black, tri(t, c, half));
        break;
      case "flash_white":
        fx.white = Math.max(fx.white, tri(t, c, half));
        break;
      case "blur":
        fx.blur = Math.max(fx.blur, tri(t, c, half));
        break;
      case "glitch":
        if (Math.abs(t - c) <= half) fx.glitch = Math.max(fx.glitch, 1);
        break;
      default:
        break;
    }
  }
  fx.gain = 1 - fx.black;
  return fx;
}

/** Deterministic jitter in [-1, 1] for the glitch at time t (changes every ~1/30 s). */
export function glitchJitter(t: number): number {
  const k = Math.floor(t * 30);
  const v = Math.sin(k * 12.9898) * 43758.5453;
  return (v - Math.floor(v)) * 2 - 1;
}
