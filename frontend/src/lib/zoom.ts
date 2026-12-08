/**
 * Punch-in zoom — EXACTLY ARCHITECTURE §16.3 (mirror of backend `services/zoom.py`).
 *
 * ```
 * smoothstep(u) = u²(3-2u), u ∈ [0,1]
 * e_k(t) = 0 outside [start,end]; smoothstep ramp 0→1 over [start, start+ease], 1 in between, 1→0 over [end-ease, end]
 *          (ease is limited to (end-start)/2)
 * z(t) = 1 + max_k (scale_k - 1)·e_k(t);  the active event with the largest (scale-1)·e > 0 gives the center
 *        (ties → first in list order; none → (0.5, 0.5))
 * zoom_punch transitions (§16.4) multiply: p(t) = 1 + 0.15·(1 - smoothstep((t - c) / d)) on [c, c + d]
 * Z = z(t)·Π p(t);  visible window of the W×H frame: width W/Z, height H/Z, corner = (x·W·(1-1/Z), y·H·(1-1/Z))
 * ```
 * Applied on the reframed frame, before subtitles/overlays (texts are not scaled). Shared cases:
 * backend/tests/fixtures/zoom_cases.json.
 */
import type { ZoomEvent } from "@/lib/api/types";

export type ZoomLike = Pick<ZoomEvent, "start" | "end" | "scale" | "x" | "y" | "ease">;

/** zoom_punch transition: extra zoom at the cut, eased back to 1 (backend `zoom.PUNCH_SCALE`). */
export const PUNCH_SCALE = 1.15;

/** A zoom_punch transition: cut at output time c, duration d. */
export interface Punch {
  c: number;
  d: number;
}

export function smoothstep(u: number): number {
  const v = Math.min(1, Math.max(0, u));
  return v * v * (3 - 2 * v);
}

/** Envelope e(t) ∈ [0, 1] of one zoom event. */
export function zoomEnvelope(ev: ZoomLike, t: number): number {
  if (t < ev.start || t > ev.end) return 0;
  const ease = Math.min(Math.max(0, ev.ease), (ev.end - ev.start) / 2);
  if (ease <= 0) return 1;
  if (t < ev.start + ease) return smoothstep((t - ev.start) / ease);
  if (t > ev.end - ease) return smoothstep((ev.end - t) / ease);
  return 1;
}

export interface ZoomState {
  /** zoom factor z ≥ 1 */
  z: number;
  /** normalized center of the dominant event (0.5, 0.5 when no event is active) */
  x: number;
  y: number;
}

/** Product of the zoom_punch factors active at t. */
export function punchFactor(t: number, punches: readonly Punch[]): number {
  let f = 1;
  for (const { c, d } of punches) {
    if (d > 0 && c <= t && t <= c + d) f *= 1 + (PUNCH_SCALE - 1) * (1 - smoothstep((t - c) / d));
  }
  return f;
}

/** Z(t) (zooms × punches) and the center of the dominant active zoom. */
export function zoomAt(events: readonly ZoomLike[], t: number, punches: readonly Punch[] = []): ZoomState {
  let best = 0;
  let x = 0.5;
  let y = 0.5;
  for (const ev of events) {
    const v = (ev.scale - 1) * zoomEnvelope(ev, t);
    if (v > best) {
      best = v;
      x = ev.x;
      y = ev.y;
    }
  }
  return { z: (1 + best) * punchFactor(t, punches), x, y };
}

export interface ZoomWindow {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Visible window (output pixels) of a W×H frame for zoom z centred at normalized (x, y). */
export function zoomWindow(W: number, H: number, state: ZoomState): ZoomWindow {
  const z = state.z;
  const k = 1 - 1 / z;
  return { x: state.x * W * k, y: state.y * H * k, w: W / z, h: H / z };
}

/**
 * CSS transform (transform-origin 0 0) that shows `zoomWindow` on a frame of frameW×frameH CSS px:
 * p' = z·(p − corner).
 */
export function zoomCssTransform(frameW: number, frameH: number, state: ZoomState): string {
  if (state.z <= 1 + 1e-6) return "none";
  const win = zoomWindow(frameW, frameH, state);
  return `scale(${state.z}) translate(${-win.x}px, ${-win.y}px)`;
}
