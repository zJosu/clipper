/**
 * React Query keys. Hierarchy (prefix invalidation):
 *   ['system', …]                  health / capabilities
 *   ['settings']                   AppSettings
 *   ['meta', …]                    content types, subtitle presets, fonts
 *   ['projects', params]           ProjectSummary[] lists
 *   ['project', id]                ProjectRead
 *   ['project-artifact', id, kind] transcript / scenes / waveform (kept out of ['project', id] so that
 *                                  frequent project invalidations do not refetch large artifacts)
 *   ['clips', 'project', id, sort] ClipRead[] per project
 *   ['clips', 'library', params]   ClipList (global library)
 *   ['clip', id]                   ClipRead
 *   ['jobs', params]               JobRead[] lists
 *   ['job', id]                    JobRead
 *   ['storyboard', request]        Storyboard (v2)
 *   ['templates']                  BrandTemplateRead[] (v2)   ['template', id] BrandTemplateRead
 *   ['assets']                     AssetRead[] (v2)
 *   ['fillers', excludeProject]    FillerOption[] (split-screen filler videos)
 */
import type { ClipSort, JobListParams, LibraryClipParams, ProjectListParams, StoryboardRequest } from "./types";

export type ArtifactKind = "transcript" | "scenes" | "waveform";

export const queryKeys = {
  health: () => ["system", "health"] as const,
  capabilities: () => ["system", "capabilities"] as const,
  settings: () => ["settings"] as const,
  contentTypes: () => ["meta", "content-types"] as const,
  subtitlePresets: () => ["meta", "subtitle-presets"] as const,
  fonts: () => ["meta", "fonts"] as const,

  projectsAll: () => ["projects"] as const,
  projects: (params: ProjectListParams = {}) => ["projects", params] as const,
  project: (id: string) => ["project", id] as const,
  artifactsOf: (projectId: string) => ["project-artifact", projectId] as const,
  artifact: (projectId: string, kind: ArtifactKind) => ["project-artifact", projectId, kind] as const,

  clipsAll: () => ["clips"] as const,
  projectClipsAll: (projectId: string) => ["clips", "project", projectId] as const,
  projectClips: (projectId: string, sort: ClipSort | undefined) =>
    ["clips", "project", projectId, sort ?? "default"] as const,
  libraryAll: () => ["clips", "library"] as const,
  library: (params: LibraryClipParams = {}) => ["clips", "library", params] as const,
  clip: (id: string) => ["clip", id] as const,

  jobsAll: () => ["jobs"] as const,
  jobs: (params: JobListParams = {}) => ["jobs", params] as const,
  job: (id: string) => ["job", id] as const,

  // v2
  storyboard: (req: StoryboardRequest) =>
    ["storyboard", req.url ?? null, req.upload_id ?? null, req.count ?? 60] as const,
  templates: () => ["templates"] as const,
  template: (id: string) => ["template", id] as const,
  assets: () => ["assets"] as const,
  fillersAll: () => ["fillers"] as const,
  fillers: (excludeProject: string | null) => ["fillers", excludeProject] as const,
} as const;
