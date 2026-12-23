/**
 * Enum value lists, UI labels and backend default values (mirrors backend/app/schemas defaults).
 * Prefer server data (GET /api/settings, /api/subtitles/presets) when available; these
 * defaults exist so forms can render before that data arrives.
 */
import type {
  AspectRatio,
  ClipSort,
  ClipStatus,
  ExportSettings,
  GenerationSettings,
  JobKind,
  JobStatus,
  PipelineStageKey,
  ReframeMethod,
  Resolution,
  RightsBasis,
  SubtitlePresetId,
  SubtitleStyle,
} from "./types";

export const ASPECT_RATIOS: readonly AspectRatio[] = ["9:16", "1:1", "4:5", "16:9"];
export const ASPECT_RATIO_LABELS: Record<AspectRatio, string> = {
  "9:16": "Vertical 9:16",
  "1:1": "Square 1:1",
  "4:5": "Portrait 4:5",
  "16:9": "Landscape 16:9",
};

export const RESOLUTIONS: readonly Resolution[] = ["720p", "1080p", "4k"];
export const RESOLUTION_LABELS: Record<Resolution, string> = {
  "720p": "720p",
  "1080p": "1080p",
  "4k": "4K",
};

export const REFRAME_METHODS: readonly ReframeMethod[] = ["smart", "center", "manual", "fit", "split"];
export const REFRAME_METHOD_LABELS: Record<ReframeMethod, string> = {
  smart: "Smart crop",
  center: "Center crop",
  manual: "Manual",
  fit: "Fit with blur",
  split: "Split screen",
};

export const RIGHTS_BASES: readonly RightsBasis[] = [
  "own_content",
  "explicit_permission",
  "creative_commons",
  "public_domain",
  "other",
];
export const RIGHTS_BASIS_LABELS: Record<RightsBasis, string> = {
  own_content: "I own this content",
  explicit_permission: "I have explicit permission",
  creative_commons: "Creative Commons license",
  public_domain: "Public domain",
  other: "Other authorization",
};

export const CLIP_SORTS: readonly ClipSort[] = ["relevance", "score", "duration", "chronological", "created"];
export const CLIP_SORT_LABELS: Record<ClipSort, string> = {
  relevance: "Relevance",
  score: "Score",
  duration: "Duration",
  chronological: "Chronological",
  created: "Recently created",
};

export const CLIP_STATUSES: readonly ClipStatus[] = ["proposed", "approved", "rejected", "exported"];

export const SUBTITLE_PRESET_IDS: readonly SubtitlePresetId[] = [
  "bold_pop",
  "clean",
  "karaoke_violet",
  "boxed",
  "minimal",
];
export const SUBTITLE_PRESET_LABELS: Record<SubtitlePresetId, string> = {
  bold_pop: "Bold Pop",
  clean: "Clean",
  karaoke_violet: "Karaoke Violet",
  boxed: "Boxed",
  minimal: "Minimal",
};

export const JOB_KIND_LABELS: Record<JobKind, string> = {
  pipeline: "Clip generation",
  reanalyze: "Re-analysis",
  preview: "Preview render",
  export: "Export",
  publish_texts: "Publish texts",
};

export const PIPELINE_STAGE_LABELS: Record<PipelineStageKey, string> = {
  metadata: "Fetching metadata",
  import: "Importing video",
  audio: "Extracting audio",
  transcribe: "Transcribing",
  scenes: "Detecting scenes",
  analyze: "Analyzing content",
  select: "Selecting clips",
  previews: "Rendering previews",
};

/** Job statuses that will not change anymore without user action. */
export const TERMINAL_JOB_STATUSES: readonly JobStatus[] = ["succeeded", "failed", "cancelled", "interrupted"];
/** Job statuses counted as "in the queue" (sidebar badge, polling). */
export const ACTIVE_JOB_STATUSES: readonly JobStatus[] = ["queued", "running"];

export function isJobActive(status: JobStatus): boolean {
  return status === "queued" || status === "running";
}

export function isJobTerminal(status: JobStatus): boolean {
  return (TERMINAL_JOB_STATUSES as readonly string[]).includes(status);
}

/** Mirrors SubtitleStyle() defaults in backend/app/schemas/editing.py. */
export const DEFAULT_SUBTITLE_STYLE: SubtitleStyle = {
  preset: "bold_pop",
  font_family: "Montserrat",
  font_weight: 800,
  font_size: 72,
  uppercase: true,
  text_color: "#FFFFFF",
  highlight_color: "#FACC15",
  highlight_mode: "color",
  outline_color: "#000000",
  outline_width: 6,
  shadow_color: "#000000",
  shadow_depth: 2,
  box_color: null,
  box_opacity: 0.6,
  position_y: 0.7,
  max_words_per_cue: 3,
  max_chars_per_line: 22,
};

/** Mirrors GenerationSettings() defaults in backend/app/schemas/settings.py. */
export const DEFAULT_GENERATION_SETTINGS: GenerationSettings = {
  clip_count: "auto",
  min_duration: 20,
  max_duration: 60,
  aspect_ratio: "9:16",
  resolution: "1080p",
  source_language: null,
  subtitle_language: null,
  subtitles_enabled: true,
  remove_silences: false,
  reframe_method: "smart",
  content_types: [],
  min_score: 40,
  subtitle_style: DEFAULT_SUBTITLE_STYLE,
  ranges: [],
  auto_hook: true,
  auto_zoom: true,
  template_id: null,
  filler: null,
  auto_motion: true,
};

/** Mirrors ExportSettings() defaults in backend/app/schemas/editing.py. */
export const DEFAULT_EXPORT_SETTINGS: ExportSettings = {
  aspect_ratio: "9:16",
  resolution: "1080p",
  fps: null,
  burn_subtitles: true,
  normalize_audio: true,
  remove_silences: false,
  min_silence_s: 0.6,
  video_bitrate_mbps: null,
  export_srt: true,
  export_ass: true,
  include_attribution: true,
};

/** Validation bounds from the Pydantic models (for form inputs / sliders). */
export const LIMITS = {
  clipCount: { min: 1, max: 30 },
  minDuration: { min: 5, max: 180 },
  maxDuration: { min: 8, max: 300 },
  minScore: { min: 0, max: 100 },
  instructionsMaxLength: 4000,
  rightsNoteMaxLength: 2000,
  clipTitleMaxLength: 200,
  projectTitleMaxLength: 300,
  creatorNotesMaxLength: 10000,
  attributionMaxLength: 4000,
  volume: { min: 0, max: 3 },
  zoom: { min: 1, max: 3 },
  splitRatio: { min: 0.2, max: 0.8 },
  backgroundBlur: { min: 0, max: 100 },
  fontSize: { min: 16, max: 200 },
  positionY: { min: 0.05, max: 0.95 },
  batchExportMax: 100,
} as const;
