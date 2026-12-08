import { REFRAME_METHOD_LABELS, RESOLUTION_LABELS } from "@/lib/api/constants";
import type { GenerationSettings } from "@/lib/api/types";

import { languageLabel } from "./languages";

/** One-line summary of generation settings ("Auto clips · 20–60 s · 9:16 · 1080p · Smart crop · Subtitles"). */
export function summarizeSettings(s: GenerationSettings): string[] {
  const parts = [
    s.clip_count === "auto" ? "Auto clip count" : `${s.clip_count} clips`,
    `${s.min_duration}–${s.max_duration} s`,
    s.aspect_ratio,
    RESOLUTION_LABELS[s.resolution],
    REFRAME_METHOD_LABELS[s.reframe_method],
    s.subtitles_enabled
      ? s.subtitle_language
        ? `Subtitles → ${languageLabel(s.subtitle_language)}`
        : "Subtitles"
      : "No subtitles",
  ];
  if (s.source_language) parts.push(languageLabel(s.source_language));
  if (s.remove_silences) parts.push("Silences removed");
  if (s.min_score > 0) parts.push(`Min score ${s.min_score}`);
  if (s.auto_hook) parts.push("Hook text");
  if (s.auto_zoom) parts.push("Auto zooms");
  if (s.template_id) parts.push("Brand template");
  return parts;
}
