/** Brand template defaults and pure helpers (unit-tested). Mirrors BrandTemplate() in schemas/composition.py. */
import { DEFAULT_SUBTITLE_STYLE } from "@/lib/api/constants";
import type {
  BrandTemplateRead,
  Bumper,
  OverlayAnimation,
  OverlayStyle,
  TemplateWrite,
  TransitionType,
  Watermark,
  WatermarkPosition,
} from "@/lib/api/types";

/** OverlayStyle() defaults (backend). */
export const DEFAULT_HOOK_STYLE: OverlayStyle = {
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

export function newTemplate(name = "New template"): TemplateWrite {
  return {
    name,
    subtitle_style: { ...DEFAULT_SUBTITLE_STYLE },
    hook_style: { ...DEFAULT_HOOK_STYLE },
    hook_animation: "pop",
    hook_duration: 3,
    reframe_method: null,
    default_transition: { type: "none", duration: 0.3 },
    auto_zoom: true,
    watermark: null,
    intro: null,
    outro: null,
    is_default: false,
  };
}

/** Request body for PUT from a read model (drops `id`). */
export function toWrite(t: BrandTemplateRead): TemplateWrite {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { id, ...rest } = t;
  return rest;
}

export const DEFAULT_WATERMARK = (asset_id: string): Watermark => ({
  asset_id,
  position: "top_right",
  scale: 0.18,
  opacity: 0.85,
  margin: 0.04,
});

export const DEFAULT_BUMPER = (asset_id: string): Bumper => ({ asset_id, duration: 2 });

export const WATERMARK_POSITIONS: { value: WatermarkPosition; label: string }[] = [
  { value: "top_left", label: "Top left" },
  { value: "top_right", label: "Top right" },
  { value: "center", label: "Center" },
  { value: "bottom_left", label: "Bottom left" },
  { value: "bottom_right", label: "Bottom right" },
];

export const HOOK_ANIMATIONS: { value: OverlayAnimation; label: string }[] = [
  { value: "pop", label: "Pop" },
  { value: "fade", label: "Fade" },
  { value: "slide_up", label: "Slide up" },
  { value: "typewriter", label: "Typewriter" },
  { value: "none", label: "None" },
];

export const TRANSITION_OPTIONS: { value: TransitionType; label: string }[] = [
  { value: "none", label: "Cut (none)" },
  { value: "fade_black", label: "Fade to black" },
  { value: "flash_white", label: "White flash" },
  { value: "zoom_punch", label: "Zoom punch" },
  { value: "blur", label: "Blur" },
  { value: "glitch", label: "Glitch" },
];

/**
 * Watermark box on a frame of W×H (px), as the renderer places it: width = scale·W (height from the image aspect),
 * margin = margin·W from the chosen edges; "center" ignores the margin.
 */
export function watermarkRect(
  wm: Pick<Watermark, "position" | "scale" | "margin">,
  aspect: number,
  W: number,
  H: number,
): { left: number; top: number; width: number; height: number } {
  const width = wm.scale * W;
  const height = width / (aspect > 0 ? aspect : 1);
  const m = wm.margin * W;
  let left = (W - width) / 2;
  let top = (H - height) / 2;
  if (wm.position.endsWith("left")) left = m;
  if (wm.position.endsWith("right")) left = W - m - width;
  if (wm.position.startsWith("top")) top = m;
  if (wm.position.startsWith("bottom")) top = H - m - height;
  return { left, top, width, height };
}

/** Short human summary for template cards. */
export function templateFeatures(t: TemplateWrite): string[] {
  const out: string[] = [];
  out.push(`Hook ${t.hook_duration}s`);
  if (t.auto_zoom) out.push("Auto zoom");
  if (t.default_transition.type !== "none") {
    out.push(TRANSITION_OPTIONS.find((o) => o.value === t.default_transition.type)?.label ?? t.default_transition.type);
  }
  if (t.watermark) out.push("Watermark");
  if (t.intro) out.push("Intro");
  if (t.outro) out.push("Outro");
  return out;
}

/** Client-side validation mirroring the backend constraints that the form can violate. */
export function validateTemplate(t: TemplateWrite): string | null {
  if (!t.name.trim()) return "Give the template a name.";
  if (t.name.trim().length > 80) return "The name can't be longer than 80 characters.";
  return null;
}
