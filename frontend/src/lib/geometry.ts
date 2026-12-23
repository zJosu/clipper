/**
 * Shared crop geometry — the exact mirror of `backend/app/services/reframing.py` (ARCHITECTURE Appendix B).
 *
 *   if W*ah > H*aw:  ch = H;  cw = H*aw/ah        else: cw = W;  ch = W*ah/aw
 *   cw = cw / z;  ch = ch / z;  cw = 2*floor(cw/2);  ch = 2*floor(ch/2)
 *   x = clamp(round(cx*W - cw/2), 0, W-cw);   y = clamp(round(cy*H - ch/2), 0, H-ch)
 *   keyframes: linear interpolation of (cx, cy) in clip time, extremes held outside, clamp afterwards.
 *
 * `round` is JavaScript `Math.round` (half towards +∞); the backend implements it as floor(v + 0.5).
 * The live preview uses these numbers so it frames exactly what FFmpeg renders. Pure functions only.
 */
import type { AspectRatio, CropKeyframe, ReframePlan, Resolution, SplitRegion } from "@/lib/api/types";

export interface Size {
  w: number;
  h: number;
}

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface CropSize {
  cw: number;
  ch: number;
}

export interface Center {
  cx: number;
  cy: number;
}

export function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(v, lo), hi);
}

/** "9:16" → [9, 16] */
export function aspectRatio(aspect: AspectRatio | string): [number, number] {
  const [w, h] = aspect.split(":").map((v) => Number.parseInt(v, 10));
  if (!(w > 0) || !(h > 0)) throw new Error(`Invalid aspect ratio '${aspect}'`);
  return [w, h];
}

/** Crop window size for the target ratio aw:ah (Appendix B). */
export function cropSize(W: number, H: number, aw: number, ah: number, zoom = 1): CropSize {
  if (!(W > 0) || !(H > 0) || !(aw > 0) || !(ah > 0)) throw new Error(`Invalid crop geometry ${W}x${H} → ${aw}:${ah}`);
  const z = Math.max(1, zoom);
  let cw: number;
  let ch: number;
  if (W * ah > H * aw) {
    ch = H;
    cw = (H * aw) / ah;
  } else {
    cw = W;
    ch = (W * ah) / aw;
  }
  cw = cw / z;
  ch = ch / z;
  return { cw: Math.max(2, 2 * Math.floor(cw / 2)), ch: Math.max(2, 2 * Math.floor(ch / 2)) };
}

/** Top-left of a cw×ch window centered at normalized (cx, cy), clamped inside the source. */
export function cropRect(W: number, H: number, cw: number, ch: number, cx: number, cy: number): { x: number; y: number } {
  return {
    x: clamp(Math.round(cx * W - cw / 2), 0, W - cw),
    y: clamp(Math.round(cy * H - ch / 2), 0, H - ch),
  };
}

export function sortKeyframes(keyframes: readonly CropKeyframe[]): CropKeyframe[] {
  return [...keyframes].sort((a, b) => a.t - b.t);
}

/** Normalized crop center at clip time t: linear between keyframes, extremes held before/after. */
export function interpolateCenter(keyframes: readonly CropKeyframe[], t: number): Center {
  if (keyframes.length === 0) return { cx: 0.5, cy: 0.5 };
  const kfs = sortKeyframes(keyframes);
  const first = kfs[0];
  const last = kfs[kfs.length - 1];
  if (t <= first.t) return { cx: first.x, cy: first.y };
  if (t >= last.t) return { cx: last.x, cy: last.y };
  for (let i = 0; i < kfs.length - 1; i++) {
    const a = kfs[i];
    const b = kfs[i + 1];
    if (a.t <= t && t < b.t) {
      if (b.t - a.t <= 0) return { cx: b.x, cy: b.y };
      const f = (t - a.t) / (b.t - a.t);
      return { cx: a.x + (b.x - a.x) * f, cy: a.y + (b.y - a.y) * f };
    }
  }
  return { cx: last.x, cy: last.y };
}

/** Keyframes FFmpeg uses for CENTER / SMART / MANUAL (CENTER or no keyframes → static center). */
export function effectiveKeyframes(plan: Pick<ReframePlan, "method" | "keyframes">): CropKeyframe[] {
  if (plan.method === "center" || plan.keyframes.length === 0) return [{ t: 0, x: 0.5, y: 0.5 }];
  return sortKeyframes(plan.keyframes);
}

/** Exact crop window applied at clip time t for crop-based methods (center / smart / manual). */
export function cropAt(
  plan: Pick<ReframePlan, "method" | "keyframes" | "zoom">,
  W: number,
  H: number,
  aw: number,
  ah: number,
  t: number,
): Rect {
  const { cw, ch } = cropSize(W, H, aw, ah, plan.zoom);
  const { cx, cy } = interpolateCenter(effectiveKeyframes(plan), t);
  const { x, y } = cropRect(W, H, cw, ch, cx, cy);
  return { x, y, w: cw, h: ch };
}

/** Normalized center that places the top-left of a cw×ch window at (x, y) — inverse of `cropRect` (for dragging). */
export function centerForTopLeft(W: number, H: number, cw: number, ch: number, x: number, y: number): Center {
  const cx = (clamp(x, 0, W - cw) + cw / 2) / W;
  const cy = (clamp(y, 0, H - ch) + ch / 2) / H;
  return { cx: clamp(cx, 0, 1), cy: clamp(cy, 0, 1) };
}

/** max(2, 2*round(v/2)) — backend `_even`. */
export function even(v: number): number {
  return Math.max(2, 2 * Math.round(v / 2));
}

// --------------------------------------------------------------------------- output sizes (rendering.py)
const SHORT_SIDE: Record<Resolution, number> = { "720p": 720, "1080p": 1080, "4k": 2160 };

/** Output frame: the short side equals the resolution (9:16 + 1080p → 1080×1920). */
export function outputSize(aspect: AspectRatio, resolution: Resolution): Size {
  const [aw, ah] = aspectRatio(aspect);
  const short = SHORT_SIDE[resolution];
  if (aw <= ah) return { w: short, h: even((short * ah) / aw) };
  return { w: even((short * aw) / ah), h: short };
}

/** Preview frame (short side ≈ 540 with the exact aspect, both sides even): 9:16 → 540×960, 4:5 → 544×680. */
export function previewSize(aspect: AspectRatio): Size {
  const [aw, ah] = aspectRatio(aspect);
  const lo = Math.min(aw, ah);
  const hi = Math.max(aw, ah);
  let short = 540;
  while ((short * hi) % lo !== 0 || ((short * hi) / lo) % 2 !== 0 || short % 2 !== 0) short += 2;
  const long = (short * hi) / lo;
  return aw <= ah ? { w: short, h: long } : { w: long, h: short };
}

// --------------------------------------------------------------------------- split (reframing._region_crop)
export const DEFAULT_SPLIT_TOP: SplitRegion = { x: 0, y: 0, w: 0.5, h: 1 };
export const DEFAULT_SPLIT_BOTTOM: SplitRegion = { x: 0.5, y: 0, w: 0.5, h: 1 };

/** Crop (pixels) with the panel's aspect, as large as possible inside `region`, centered on it. */
export function regionCrop(region: SplitRegion, W: number, H: number, panelW: number, panelH: number): Rect {
  const rx = region.x * W;
  const ry = region.y * H;
  const rw = Math.min(region.w * W, W - rx);
  const rh = Math.min(region.h * H, H - ry);
  const pa = panelW / panelH;
  let cw: number;
  let ch: number;
  if (rw / rh > pa) {
    ch = rh;
    cw = rh * pa;
  } else {
    cw = rw;
    ch = rw / pa;
  }
  const icw = Math.min(W, Math.max(2, 2 * Math.floor(cw / 2)));
  const ich = Math.min(H, Math.max(2, 2 * Math.floor(ch / 2)));
  const cx = rx + rw / 2;
  const cy = ry + rh / 2;
  return {
    x: clamp(Math.round(cx - icw / 2), 0, W - icw),
    y: clamp(Math.round(cy - ich / 2), 0, H - ich),
    w: icw,
    h: ich,
  };
}

export interface SplitLayout {
  topH: number;
  bottomH: number;
  top: Rect;
  bottom: Rect;
}

/** Panel heights and source crops of a SPLIT plan for an output of outW×outH (vstack top/bottom). */
export function splitLayout(
  plan: Pick<ReframePlan, "split_top" | "split_bottom" | "split_ratio">,
  W: number,
  H: number,
  outW: number,
  outH: number,
): SplitLayout {
  const topH = Math.min(outH - 2, Math.max(2, even(outH * plan.split_ratio)));
  const bottomH = outH - topH;
  return {
    topH,
    bottomH,
    top: regionCrop(plan.split_top ?? DEFAULT_SPLIT_TOP, W, H, outW, topH),
    bottom: regionCrop(plan.split_bottom ?? DEFAULT_SPLIT_BOTTOM, W, H, outW, bottomH),
  };
}

/**
 * Split-screen filler (backend `filler_panels` / `seam_y`): height of the clip panel and of the filler panel in an
 * output `outH` px tall (both even), and where the clip panel starts.
 */
export function fillerPanels(
  outH: number,
  ratio: number,
  position: "bottom" | "top",
): { mainH: number; fillerH: number; mainY: number; fillerY: number; seam: number } {
  const mainH = Math.min(Math.max(even(outH * ratio), 2), outH - 2);
  const fillerH = outH - mainH;
  const top = position === "top";
  return {
    mainH,
    fillerH,
    mainY: top ? fillerH : 0,
    fillerY: top ? 0 : mainH,
    seam: top ? 1 - ratio : ratio,
  };
}

/** Region keeping the panel aspect (normalized units), centered at (cx, cy) and clamped — used when dragging. */
export function moveRegion(region: SplitRegion, cx: number, cy: number): SplitRegion {
  const w = clamp(region.w, 0.01, 1);
  const h = clamp(region.h, 0.01, 1);
  return { x: clamp(cx - w / 2, 0, 1 - w), y: clamp(cy - h / 2, 0, 1 - h), w, h };
}

// --------------------------------------------------------------------------- fit (FIT method)
/** Foreground rect of FIT: source scaled to fit (force_original_aspect_ratio=decrease, divisible by 2), centered. */
export function fitRect(W: number, H: number, outW: number, outH: number): Rect {
  const s = Math.min(outW / W, outH / H);
  const w = Math.max(2, 2 * Math.floor(Math.round(W * s) / 2));
  const h = Math.max(2, 2 * Math.floor(Math.round(H * s) / 2));
  return { x: Math.floor((outW - w) / 2), y: Math.floor((outH - h) / 2), w, h };
}

/** Background blur (gaussian sigma in output pixels) for FIT, scaled to a frame of width `frameW`. */
export function fitBlurSigma(backgroundBlur: number, frameW: number): number {
  return backgroundBlur > 0 ? (backgroundBlur * 0.5 * frameW) / 1080 : 0;
}

/** Cover rect: the source scaled to cover a frame of frameW×frameH, centered (FIT background). */
export function coverRect(W: number, H: number, frameW: number, frameH: number): Rect {
  const s = Math.max(frameW / W, frameH / H);
  const w = W * s;
  const h = H * s;
  return { x: (frameW - w) / 2, y: (frameH - h) / 2, w, h };
}

// --------------------------------------------------------------------------- CSS mapping
/**
 * Placement of the full source frame (size W×H) inside a viewport of viewW×viewH so that the source region
 * `crop` exactly fills the viewport (crop aspect ≈ viewport aspect). Returns the CSS box of the video element.
 */
export function cropToCss(crop: Rect, W: number, H: number, viewW: number, viewH: number): Rect {
  const sx = viewW / crop.w;
  const sy = viewH / crop.h;
  return { x: -crop.x * sx, y: -crop.y * sy, w: W * sx, h: H * sy };
}
