import type { View } from "./timeline-utils";

/** Geometry and snapping shared by the timeline lanes (all times are OUTPUT time unless stated). */
export interface TimelineCtx {
  view: View;
  /** visible width (px) */
  width: number;
  viewEnd: number;
  /** output duration */
  total: number;
  xOf: (t: number) => number;
  /** output time under a pointer x (clientX) */
  timeAt: (clientX: number) => number;
  /** snapping in output time (null when nothing is close, snapping is off or Alt is held) */
  snapOut: (t: number, altKey: boolean, exclude?: readonly number[]) => number | null;
  /** snapping in SOURCE time (segment trims) */
  snapSrc: (s: number, altKey: boolean) => number | null;
  setSnapLine: (t: number | null) => void;
}
