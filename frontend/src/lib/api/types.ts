/**
 * Hand-written mirror of the backend API contract (backend/app/schemas/*.py, ARCHITECTURE Appendix B).
 *
 * Conventions:
 * - Python `datetime` → ISO-8601 `string`.
 * - Response models list every field as required: Pydantic always serializes defaults.
 * - Request-only models (ProjectCreate, ClipUpdate, …) mark fields with server defaults as optional.
 * - Keep in sync with the backend; `npm run gen:api` produces `openapi.d.ts` for cross-checking.
 */

// --------------------------------------------------------------------------- common enums
export type SourceType = "youtube" | "url" | "local";
export type AspectRatio = "9:16" | "1:1" | "4:5" | "16:9";
export type Resolution = "720p" | "1080p" | "4k";
export type ReframeMethod = "center" | "smart" | "manual" | "fit" | "split";
export type RightsBasis =
  | "own_content"
  | "explicit_permission"
  | "creative_commons"
  | "public_domain"
  | "other";
export type LicenseKind = "creative_commons" | "standard" | "public_domain" | "unknown" | "local_file";
export type ProjectStatus =
  | "draft"
  | "queued"
  | "processing"
  | "ready"
  | "failed"
  | "cancelled"
  | "interrupted";
export type JobKind = "pipeline" | "reanalyze" | "preview" | "export" | "publish_texts";
export type JobStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "interrupted"
  /** Paused on a recoverable error waiting for the user's decision (retry / continue). */
  | "needs_attention";
export type StageStatus = "pending" | "running" | "done" | "skipped" | "failed" | "cancelled";
export type ClipStatus = "proposed" | "approved" | "rejected" | "exported";
export type ClipOrigin = "ai" | "signals" | "manual";
export type ClipSort = "relevance" | "score" | "duration" | "chronological" | "created";
/** Pipeline stage keys (ARCHITECTURE §5). Jobs of other kinds may use their own keys. */
export type PipelineStageKey =
  | "metadata"
  | "import"
  | "audio"
  | "transcribe"
  | "scenes"
  | "analyze"
  | "select"
  | "previews";
export type SelectionMode = "ai" | "signals_only";

/** Stable error codes (backend/app/core/errors.py) plus client-side codes. */
export type ErrorCode =
  | "invalid_url"
  | "unsupported_source"
  | "video_unavailable"
  | "video_private"
  | "video_drm"
  | "login_required"
  | "download_not_authorized"
  | "license_unverifiable"
  | "rights_not_confirmed"
  | "download_failed"
  | "invalid_media"
  | "ffmpeg_failed"
  | "ffmpeg_missing"
  | "no_audio_stream"
  | "no_video_stream"
  | "transcription_failed"
  | "llm_unavailable"
  | "model_not_installed"
  | "llm_bad_response"
  | "insufficient_disk_space"
  | "cancelled"
  | "interrupted"
  | "not_found"
  | "conflict"
  | "validation_error"
  | "not_reviewed"
  | "internal_error"
  | "motion_unavailable"
  // client-side only
  | "network_error"
  | "http_error"
  | "bad_response";

// --------------------------------------------------------------------------- media.py
export interface SourceMetadata {
  source_type: SourceType;
  url: string | null;
  video_id: string | null;
  extractor: string | null;
  title: string;
  author: string | null;
  author_url: string | null;
  /** seconds */
  duration: number | null;
  thumbnail_url: string | null;
  description: string | null;
  /** YYYYMMDD */
  upload_date: string | null;
  view_count: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  license: string | null;
  is_live: boolean;
  availability: string | null;
  /** bytes, best format */
  filesize_approx: number | null;
  language: string | null;
  chapters: Array<Record<string, number | string>>;
  /** YouTube "Most replayed" buckets: {start_time, end_time, value 0–1} */
  heatmap: Array<Record<string, number>>;
}

export interface MediaStream {
  index: number;
  codec_type: string;
  codec_name: string | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  sample_rate: number | null;
  channels: number | null;
  duration: number | null;
  bit_rate: number | null;
}

export interface MediaInfo {
  path: string;
  duration: number;
  size_bytes: number;
  format_name: string;
  width: number;
  height: number;
  fps: number;
  video_codec: string | null;
  has_audio: boolean;
  audio_codec: string | null;
  sample_rate: number | null;
  channels: number | null;
  rotation: number;
  streams: MediaStream[];
  /** descriptive container tags (lower-case keys: title, artist, copyright, license…) */
  tags: Record<string, string>;
}

/** Automatic assessment of reuse requirements. Never a legal guarantee. */
export interface RightsAssessment {
  license_kind: LicenseKind;
  license_label: string;
  license_url: string | null;
  reuse_allowed_by_license: boolean;
  requires_user_confirmation: boolean;
  download_permitted: boolean;
  blocking_reason: string | null;
  warnings: string[];
  checked_at: string;
  /** License the uploader claims in the description when the platform reports none (unverified hint). */
  claimed_license: LicenseKind | null;
}

/** The user's declaration of authorization, stored with the project. */
export interface RightsConfirmation {
  confirmed: boolean;
  basis: RightsBasis;
  /** max 2000 chars */
  note: string;
}

export interface Attribution {
  title: string;
  author: string | null;
  source_url: string | null;
  license_label: string;
  text: string;
}

// --------------------------------------------------------------------------- analysis.py
export interface Word {
  start: number;
  end: number;
  /** Includes leading space / punctuation exactly as Whisper produced it. */
  text: string;
  probability: number | null;
}

export interface Segment {
  id: number;
  start: number;
  end: number;
  text: string;
  words: Word[];
  avg_logprob: number | null;
  no_speech_prob: number | null;
}

export interface Transcript {
  version: number;
  model: string;
  language: string | null;
  duration: number;
  segments: Segment[];
}

export interface Scene {
  index: number;
  start: number;
  end: number;
}

export interface SceneList {
  version: number;
  detector: string;
  threshold: number;
  scenes: Scene[];
}

export interface Waveform {
  version: number;
  peaks_per_second: number;
  /** 0-1 max abs amplitude per bucket */
  peaks: number[];
  duration: number;
}

/** Heuristic estimates 0-100. Not virality guarantees. */
export interface ClipScores {
  interest: number;
  retention: number;
  visual_quality: number;
  hook: number;
  overall: number;
  instruction_match: number | null;
}

// --------------------------------------------------------------------------- editing.py
/** Crop window center at clip-relative time `t` (seconds), normalized 0-1 in source coords. */
export interface CropKeyframe {
  t: number;
  x: number;
  y: number;
}

/** A source region (normalized x, y, w, h) placed in a split layout panel. */
export interface SplitRegion {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface ReframePlan {
  method: ReframeMethod;
  keyframes: CropKeyframe[];
  /** 1–3; >1 shrinks the crop window */
  zoom: number;
  /** 0–100 (FIT) */
  background_blur: number;
  split_top: SplitRegion | null;
  split_bottom: SplitRegion | null;
  /** 0.2–0.8 top panel height ratio */
  split_ratio: number;
  /** Diagnostic info from the smart reframer ("faces", "motion", "saliency") */
  source: string | null;
}

export type SubtitlePresetId = "bold_pop" | "clean" | "karaoke_violet" | "boxed" | "minimal";
export type HighlightMode = "none" | "color" | "box";

export interface SubtitleStyle {
  preset: SubtitlePresetId;
  font_family: string;
  /** 100–900 */
  font_weight: number;
  /** px at 1080 px output width (16–200) */
  font_size: number;
  uppercase: boolean;
  /** #RRGGBB */
  text_color: string;
  highlight_color: string;
  highlight_mode: HighlightMode;
  outline_color: string;
  outline_width: number;
  shadow_color: string;
  shadow_depth: number;
  box_color: string | null;
  box_opacity: number;
  /** vertical center as fraction of height (0.05–0.95) */
  position_y: number;
  max_words_per_cue: number;
  max_chars_per_line: number;
}

export interface SubtitleWord {
  /** clip-relative seconds */
  start: number;
  end: number;
  text: string;
}

export interface SubtitleCue {
  id: number;
  /** clip-relative seconds; end must be > start */
  start: number;
  end: number;
  text: string;
  /** empty → no per-word highlight */
  words: SubtitleWord[];
}

export interface SubtitleTrack {
  language: string | null;
  translated_from: string | null;
  /** true once the user edits cues manually */
  edited: boolean;
  cues: SubtitleCue[];
}

export interface ExportSettings {
  aspect_ratio: AspectRatio;
  resolution: Resolution;
  /** null → keep source fps (capped at 60) */
  fps: number | null;
  burn_subtitles: boolean;
  normalize_audio: boolean;
  remove_silences: boolean;
  /** 0.2–5 */
  min_silence_s: number;
  /** null → quality based */
  video_bitrate_mbps: number | null;
  export_srt: boolean;
  export_ass: boolean;
  include_attribution: boolean;
}

// --------------------------------------------------------------------------- settings.py
export interface GenerationSettings {
  /** "auto" or 1..30 */
  clip_count: "auto" | number;
  /** 5–180 s */
  min_duration: number;
  /** 8–300 s, must be > min_duration */
  max_duration: number;
  aspect_ratio: AspectRatio;
  resolution: Resolution;
  /** null → auto-detect */
  source_language: string | null;
  /** null → same as source */
  subtitle_language: string | null;
  subtitles_enabled: boolean;
  remove_silences: boolean;
  reframe_method: ReframeMethod;
  content_types: string[];
  /** 0–100 */
  min_score: number;
  subtitle_style: SubtitleStyle;
  /** v2: optional parts of the source to process (original video time). Empty → whole video. */
  ranges: TimeRange[];
  auto_hook: boolean;
  auto_zoom: boolean;
  template_id: string | null;
  /** split screen: filler video stacked with every new clip (null → full-frame clips) */
  filler: FillerSpec | null;
  /** AI motion graphics (keywords + emoji, progress bar, end call to action) on every new clip */
  auto_motion: boolean;
}

export type LlmProvider = "ollama" | "openai";

export interface AppSettings {
  default_generation: GenerationSettings;
  /** Where the language/vision models run: local Ollama or the OpenAI API. null → server default. */
  llm_provider: LlmProvider | null;
  llm_model: string | null;
  vision_model: string | null;
  openai_llm_model: string | null;
  openai_vision_model: string | null;
  vision_enabled: boolean;
  whisper_model: string | null;
  prefer_hw_encoder: boolean;
  auto_resume: boolean;
  logo_variant: string;
  default_template_id: string | null;
}

// --------------------------------------------------------------------------- api.py: errors
export interface ErrorInfo {
  code: ErrorCode | (string & {});
  message: string;
  recoverable: boolean;
  details: Record<string, unknown>;
}

export interface ErrorResponse {
  error: ErrorInfo;
}

// --------------------------------------------------------------------------- api.py: sources
export interface ProbeRequest {
  url: string;
}

export interface ProbeResponse {
  metadata: SourceMetadata;
  rights: RightsAssessment;
  attribution: Attribution;
  /** media already imported for another project */
  cached: boolean;
}

export interface UploadRead {
  id: string;
  filename: string;
  size_bytes: number;
  media_info: MediaInfo | null;
  created_at: string;
}

// --------------------------------------------------------------------------- api.py: jobs
export interface StageState {
  key: PipelineStageKey | (string & {});
  label: string;
  status: StageStatus;
  /** 0-1, measured */
  progress: number;
  message: string;
  started_at: string | null;
  finished_at: string | null;
  error: ErrorInfo | null;
}

export interface JobRead {
  id: string;
  project_id: string | null;
  kind: JobKind;
  status: JobStatus;
  title: string;
  stages: StageState[];
  current_stage: string | null;
  /** 0-1 overall progress */
  progress: number;
  message: string;
  error: ErrorInfo | null;
  result: Record<string, unknown>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

// --------------------------------------------------------------------------- api.py: projects
export interface UrlSource {
  type: "url";
  url: string;
}

export interface UploadSource {
  type: "upload";
  upload_id: string;
}

export type ProjectSource = UrlSource | UploadSource;

export interface ProjectCreate {
  source: ProjectSource;
  /** max 4000 chars */
  instructions?: string;
  settings?: GenerationSettings;
  rights_confirmation: RightsConfirmation;
}

export interface ProjectUpdate {
  title?: string | null;
  instructions?: string | null;
  settings?: GenerationSettings | null;
}

export interface ReanalyzeRequest {
  instructions?: string | null;
  settings?: GenerationSettings | null;
  /** delete non-manual, non-exported clips first (default true) */
  replace_existing?: boolean;
}

export interface ProjectSummary {
  id: string;
  title: string;
  author: string | null;
  source_type: SourceType;
  source_url: string | null;
  duration: number | null;
  status: ProjectStatus;
  /** backend media path (/api/media/...) — wrap with mediaUrl() */
  thumbnail_url: string | null;
  clip_count: number;
  created_at: string;
  updated_at: string;
  last_job_id: string | null;
}

export interface ProjectRead extends ProjectSummary {
  instructions: string;
  settings: GenerationSettings;
  metadata: SourceMetadata | null;
  media_info: MediaInfo | null;
  rights: RightsAssessment | null;
  rights_confirmation: RightsConfirmation | null;
  rights_confirmed_at: string | null;
  attribution: Attribution | null;
  error: ErrorInfo | null;
  selection_mode: SelectionMode | (string & {}) | null;
  transcript_language: string | null;
  has_speech: boolean | null;
  analysis_warnings: string[];
  /** backend media path for the imported file — wrap with mediaUrl() */
  source_video_url: string | null;
  /** work↔original time map ([] or one piece = whole video) */
  source_ranges: SourceRangeMap[];
  last_job: JobRead | null;
}

// --------------------------------------------------------------------------- api.py: clips
export interface ClipRead {
  id: string;
  project_id: string;
  project_title: string | null;
  rank: number;
  origin: ClipOrigin;
  status: ClipStatus;
  start: number;
  end: number;
  duration: number;
  title: string;
  description: string;
  rationale: string;
  category: string;
  scores: ClipScores;
  transcript_excerpt: string;
  hashtags: string[];
  reframe: ReframePlan;
  subtitles_enabled: boolean;
  subtitle_style: SubtitleStyle;
  subtitle_track: SubtitleTrack | null;
  volume: number;
  export_settings: ExportSettings;
  reviewed: boolean;
  creator_notes: string;
  attribution_text: string;
  segments: ClipSegment[];
  overlays: TextOverlay[];
  zooms: ZoomEvent[];
  publish: PublishTexts | null;
  template_id: string | null;
  /** split screen: muted looping video in the other half of the frame */
  filler: FillerSpec | null;
  /** motion graphics layer (rendered with HyperFrames over the captions) */
  motion: MotionSpec | null;
  preview_url: string | null;
  /** current settings differ from the rendered preview */
  preview_stale: boolean;
  thumbnail_url: string | null;
  export_url: string | null;
  exported_at: string | null;
  created_at: string;
  updated_at: string;
}

/** Manual extraction by timestamps. */
export interface ClipCreate {
  start: number;
  end: number;
  /** max 200 chars */
  title?: string;
}

export interface ClipUpdate {
  start?: number | null;
  end?: number | null;
  title?: string | null;
  description?: string | null;
  category?: string | null;
  status?: ClipStatus | null;
  reframe?: ReframePlan | null;
  subtitles_enabled?: boolean | null;
  subtitle_style?: SubtitleStyle | null;
  subtitle_track?: SubtitleTrack | null;
  /** 0–3 */
  volume?: number | null;
  export_settings?: ExportSettings | null;
  reviewed?: boolean | null;
  creator_notes?: string | null;
  attribution_text?: string | null;
  hashtags?: string[] | null;
  segments?: ClipSegment[] | null;
  overlays?: TextOverlay[] | null;
  zooms?: ZoomEvent[] | null;
  publish?: PublishTexts | null;
  template_id?: string | null;
  /** explicit null removes the filler; absent → unchanged */
  filler?: FillerSpec | null;
  /** explicit null removes the motion layer; absent → unchanged */
  motion?: MotionSpec | null;
}

export interface RegenerateSubtitlesRequest {
  /** translate to this language (null → transcript language) */
  language?: string | null;
}

export interface ExportRequest {
  /** null → clip.export_settings */
  settings?: ExportSettings | null;
}

export interface BatchExportRequest {
  /** 1–100 ids */
  clip_ids: string[];
  settings?: ExportSettings | null;
}

export interface ClipList {
  items: ClipRead[];
  total: number;
}

// --------------------------------------------------------------------------- api.py: system
export interface ModelStatus {
  name: string;
  installed: boolean;
  detail: string;
}

export interface Capabilities {
  ffmpeg_path: string;
  ffmpeg_version: string | null;
  ffmpeg_ok: boolean;
  has_libass: boolean;
  has_videotoolbox: boolean;
  has_libx264: boolean;
  ollama_reachable: boolean;
  ollama_models: string[];
  llm_provider: LlmProvider;
  /** An OpenAI API key is set (OPENAI_API_KEY in .env). */
  openai_configured: boolean;
  /** Models available to that key (listed only when the provider is OpenAI). */
  openai_models: string[];
  llm: ModelStatus;
  vision: ModelStatus | null;
  whisper: ModelStatus;
  face_detector: ModelStatus;
  /** HyperFrames motion graphics renderer (Node.js + motion/ package) */
  motion: ModelStatus | null;
  fonts: string[];
  disk_free_gb: number;
  data_dir: string;
  warnings: string[];
}

export interface ContentTypeOption {
  id: string;
  label: string;
}

export interface HealthResponse {
  status: "ok";
  version: string;
}

/** GET /api/fonts — for @font-face declarations. */
export interface FontInfo {
  family: string;
  file: string;
  /** backend media path (/api/media/fonts/<file>) */
  url: string;
  /** "400" for static files, "100 900" for variable fonts (backend FontInfo.weight is a string) */
  weight: string;
  style: "normal" | "italic";
}

export type SubtitlePresets = Record<SubtitlePresetId | (string & {}), SubtitleStyle>;

// --------------------------------------------------------------------------- query params
export interface ProjectListParams {
  limit?: number;
  offset?: number;
  q?: string;
}

export interface LibraryClipParams {
  sort?: ClipSort;
  project_id?: string;
  status?: ClipStatus;
  q?: string;
  min_score?: number;
  limit?: number;
  offset?: number;
}

export interface JobListParams {
  /** Repeatable filter (`?status=a&status=b`). */
  status?: JobStatus[];
  kind?: JobKind;
  project_id?: string;
  limit?: number;
}

// --------------------------------------------------------------------------- websocket
export interface DeletedPayload {
  id: string;
  project_id?: string | null;
}

export interface ClipsChangedPayload {
  project_id: string;
}

export type WsEventType =
  | "job.updated"
  | "project.updated"
  | "project.deleted"
  | "clip.updated"
  | "clip.deleted"
  | "clips.changed"
  | "upload.progress"
  /** Keep-alive sent by the server every 20 s; carries no data and is ignored by the cache. */
  | "ping";

/** Discriminated union of the events sent on `WS /api/ws` (WsEvent in api.py). */
export type WsEvent =
  | { type: "job.updated"; data: JobRead }
  | { type: "project.updated"; data: ProjectSummary }
  | { type: "project.deleted"; data: DeletedPayload }
  | { type: "clip.updated"; data: ClipRead }
  | { type: "clip.deleted"; data: DeletedPayload }
  | { type: "clips.changed"; data: ClipsChangedPayload }
  | { type: "upload.progress"; data: Record<string, unknown> }
  | { type: "ping"; data: Record<string, unknown> };

export type WsEventOf<T extends WsEventType> = Extract<WsEvent, { type: T }>;


// --------------------------------------------------------------------------- v2 composition
// Time conventions: see backend/app/schemas/composition.py and ARCHITECTURE §16.

export interface TimeRange {
  start: number;
  end: number;
}

export interface SourceRangeMap {
  work_start: number;
  orig_start: number;
  duration: number;
}

export interface StoryboardFrame {
  t: number;
  url: string;
}

export interface Chapter {
  title: string;
  start: number;
  end: number;
}

export interface Storyboard {
  duration: number;
  frames: StoryboardFrame[];
  chapters: Chapter[];
}

export interface StoryboardRequest {
  url?: string | null;
  upload_id?: string | null;
  count?: number;
}

export type TransitionType = "none" | "fade_black" | "flash_white" | "zoom_punch" | "blur" | "glitch";

export interface Transition {
  type: TransitionType;
  duration: number;
}

export interface ClipSegment {
  id: string;
  start: number;
  end: number;
  transition_in: Transition;
}

export interface ZoomEvent {
  id: string;
  start: number;
  end: number;
  scale: number;
  x: number;
  y: number;
  ease: number;
  origin: "ai" | "user";
}

export type OverlayPresetId = "hook_bold" | "hook_box" | "label" | "outline" | "news" | "minimal";
export type OverlayAnimation = "none" | "pop" | "fade" | "slide_up" | "typewriter";

export interface OverlayStyle {
  preset: OverlayPresetId;
  font_family: string;
  font_weight: number;
  font_size: number;
  uppercase: boolean;
  text_color: string;
  outline_color: string;
  outline_width: number;
  shadow_depth: number;
  box_color: string | null;
  box_opacity: number;
  accent_color: string;
  max_width: number;
  align: "left" | "center" | "right";
}

export interface TextOverlay {
  id: string;
  kind: "hook" | "text" | "cta";
  text: string;
  start: number;
  end: number;
  x: number;
  y: number;
  style: OverlayStyle;
  animation: OverlayAnimation;
  origin: "ai" | "user" | "template";
}

export type WatermarkPosition = "top_left" | "top_right" | "bottom_left" | "bottom_right" | "center";

export interface Watermark {
  asset_id: string;
  position: WatermarkPosition;
  scale: number;
  opacity: number;
  margin: number;
}

export interface Bumper {
  asset_id: string;
  duration: number;
}

export interface BrandTemplate {
  name: string;
  subtitle_style: SubtitleStyle;
  hook_style: OverlayStyle;
  hook_animation: OverlayAnimation;
  hook_duration: number;
  reframe_method: ReframeMethod | null;
  default_transition: Transition;
  auto_zoom: boolean;
  watermark: Watermark | null;
  intro: Bumper | null;
  outro: Bumper | null;
}

export interface BrandTemplateRead extends BrandTemplate {
  id: string;
  is_default: boolean;
}

export interface TemplateWrite extends BrandTemplate {
  is_default?: boolean;
}

/** Where a split-screen filler video comes from: a built-in loop, an uploaded video asset or another project. */
export type FillerKind = "builtin" | "asset" | "project";

export interface FillerSpec {
  kind: FillerKind;
  /** built-in name, asset id or project id */
  ref: string;
  /** share of the output height for the clip, 0.3–0.75 */
  ratio: number;
  /** where the filler panel goes */
  position: "bottom" | "top";
  /** seconds into the filler video (wrapped to its length) */
  offset: number;
}

/** Motion graphics (HyperFrames): look of the layer. */
export type MotionStyle = "pop" | "clean" | "neon";

/** A word that pops on screen (output time), with an optional emoji. */
export interface MotionKeyword {
  id: string;
  /** seconds, output time */
  t: number;
  /** 0.4–4 s */
  duration: number;
  /** 1–28 chars */
  text: string;
  emoji: string | null;
  origin: "ai" | "user";
}

export interface MotionSpec {
  enabled: boolean;
  style: MotionStyle;
  /** #RRGGBB */
  accent: string;
  /** ≤ 24 */
  keywords: MotionKeyword[];
  progress_bar: boolean;
  /** call to action shown at the end (≤ 48 chars) */
  cta: string | null;
  /** 1.5–5 s */
  cta_duration: number;
}

export interface FillerOption {
  kind: FillerKind;
  ref: string;
  label: string;
  duration: number | null;
  media_url: string;
}

export interface AssetRead {
  id: string;
  filename: string;
  kind: "image" | "video";
  width: number | null;
  height: number | null;
  duration: number | null;
  url: string;
}

export interface PlatformText {
  title: string;
  caption: string;
  hashtags: string[];
}

export interface PublishTexts {
  language: string | null;
  youtube: PlatformText;
  tiktok: PlatformText;
  instagram: PlatformText;
  generated: boolean;
  edited: boolean;
}

export interface PublishTextsRequest {
  language?: string | null;
  extra_instructions?: string;
}

export interface BatchProjectCreate {
  urls: string[];
  instructions?: string;
  settings?: GenerationSettings;
  rights_confirmation: RightsConfirmation;
}

export interface BatchItemError {
  url: string;
  error: ErrorInfo;
}

export interface BatchProjectResult {
  projects: ProjectRead[];
  errors: BatchItemError[];
}

export interface ApplyTemplateRequest {
  template_id: string;
  clip_ids: string[];
}

/** POST /api/clips/{id}/suggest-hook */
export interface SuggestHookResponse {
  text: string;
  alternatives: string[];
}
