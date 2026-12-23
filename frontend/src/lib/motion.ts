/**
 * Motion graphics layer (HyperFrames): defaults and the messages the editor sends to the live template
 * (`GET /api/media/motion/index.html?editor=1`, rendered in an iframe over the preview).
 */
import type { MotionKeyword, MotionSpec, MotionStyle } from "@/lib/api/types";

export const MOTION_STYLES: Array<{ id: MotionStyle; label: string; hint: string }> = [
  { id: "pop", label: "Pop", hint: "Big bouncy words with an outline" },
  { id: "clean", label: "Clean", hint: "White card, calm slide-up" },
  { id: "neon", label: "Neon", hint: "Glowing condensed type" },
];

export const DEFAULT_MOTION: MotionSpec = {
  enabled: true,
  style: "pop",
  accent: "#FFD60A",
  keywords: [],
  progress_bar: true,
  cta: null,
  cta_duration: 2.5,
};

export const MOTION_KEYWORD_DEFAULT_S = 1.2;
export const MOTION_MAX_KEYWORDS = 24;

export function motionVisible(m: MotionSpec | null | undefined): m is MotionSpec {
  return !!m && m.enabled && (m.keywords.length > 0 || m.progress_bar || !!m.cta?.trim());
}

/** What the template draws (same shape as the backend's `render_payload`). */
export function motionPayload(m: MotionSpec, duration: number) {
  return {
    duration: Math.max(0.1, duration),
    style: m.style,
    accent: m.accent,
    keywords: [...m.keywords]
      .filter((k) => k.t < duration)
      .sort((a, b) => a.t - b.t)
      .map((k: MotionKeyword) => ({ t: k.t, duration: k.duration, text: k.text, emoji: k.emoji || null })),
    progress_bar: m.progress_bar,
    cta: m.cta?.trim() || null,
    cta_duration: m.cta_duration,
  };
}

export type MotionPayload = ReturnType<typeof motionPayload>;

/** Messages to the template iframe. */
export type MotionMessage =
  | { type: "spec"; spec: MotionPayload | null; width?: number; height?: number }
  | { type: "seek"; t: number };

export const MOTION_READY_MESSAGE = "clipper-motion-ready";
