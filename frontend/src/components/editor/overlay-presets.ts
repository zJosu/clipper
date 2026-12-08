/**
 * On-screen text presets (ARCHITECTURE §16.5: hook_bold, hook_box, label, outline, news, minimal) and the
 * `*accent*` markup parser shared by the inspector, the timeline and the live preview.
 */
import type { OverlayPresetId, OverlayStyle } from "@/lib/api/types";
import { parseAccentRuns, type AccentRunLite } from "@/lib/overlay-layout";

/** Defaults of OverlayStyle() in backend/app/schemas/composition.py. */
export const DEFAULT_OVERLAY_STYLE: OverlayStyle = {
  preset: "hook_bold",
  font_family: "Montserrat",
  font_weight: 900,
  font_size: 84,
  uppercase: true,
  text_color: "#FFFFFF",
  outline_color: "#000000",
  outline_width: 6,
  shadow_depth: 3,
  box_color: null,
  box_opacity: 0.85,
  accent_color: "#8B5CF6",
  max_width: 0.86,
  align: "center",
};

export const OVERLAY_PRESET_IDS: OverlayPresetId[] = ["hook_bold", "hook_box", "label", "outline", "news", "minimal"];

export const OVERLAY_PRESET_LABELS: Record<OverlayPresetId, string> = {
  hook_bold: "Bold hook",
  hook_box: "Boxed hook",
  label: "Label",
  outline: "Outline",
  news: "News bar",
  minimal: "Minimal",
};

/** Mirror of backend `subtitles.OVERLAY_PRESETS`. */
const PRESETS: Record<OverlayPresetId, Partial<OverlayStyle>> = {
  hook_bold: {
    font_family: "Montserrat", font_weight: 900, font_size: 84, uppercase: true, text_color: "#FFFFFF",
    outline_color: "#000000", outline_width: 6, shadow_depth: 3, box_color: null, box_opacity: 0.85,
    accent_color: "#FACC15", max_width: 0.86, align: "center",
  },
  hook_box: {
    font_family: "Montserrat", font_weight: 800, font_size: 72, uppercase: true, text_color: "#111113",
    outline_color: "#000000", outline_width: 0, shadow_depth: 0, box_color: "#FFFFFF", box_opacity: 1,
    accent_color: "#7C3AED", max_width: 0.82, align: "center",
  },
  label: {
    font_family: "Inter", font_weight: 700, font_size: 48, uppercase: false, text_color: "#FFFFFF",
    outline_color: "#000000", outline_width: 0, shadow_depth: 0, box_color: "#000000", box_opacity: 0.6,
    accent_color: "#FACC15", max_width: 0.7, align: "center",
  },
  outline: {
    font_family: "Anton", font_weight: 400, font_size: 110, uppercase: true, text_color: "#FFFFFF",
    outline_color: "#000000", outline_width: 9, shadow_depth: 0, box_color: null, box_opacity: 0.85,
    accent_color: "#FACC15", max_width: 0.9, align: "center",
  },
  news: {
    font_family: "Inter", font_weight: 800, font_size: 54, uppercase: true, text_color: "#FFFFFF",
    outline_color: "#000000", outline_width: 0, shadow_depth: 0, box_color: "#B91C1C", box_opacity: 0.95,
    accent_color: "#FACC15", max_width: 0.9, align: "left",
  },
  minimal: {
    font_family: "Inter", font_weight: 500, font_size: 46, uppercase: false, text_color: "#FFFFFF",
    outline_color: "#000000", outline_width: 1.5, shadow_depth: 2, box_color: null, box_opacity: 0.85,
    accent_color: "#A78BFA", max_width: 0.8, align: "center",
  },
};

/** Full style of a preset. */
export function overlayPreset(id: OverlayPresetId): OverlayStyle {
  return { ...DEFAULT_OVERLAY_STYLE, ...PRESETS[id], preset: id };
}

export type AccentRun = AccentRunLite;

/** `*accent*` markup → runs (markers removed; unmatched asterisks stay literal). Same parser as the ASS. */
export function parseAccents(text: string): AccentRun[] {
  return parseAccentRuns(text).filter((r) => r.text.length > 0);
}

/** Text without accent markers. */
export function plainText(text: string): string {
  return parseAccents(text)
    .map((r) => r.text)
    .join("");
}
