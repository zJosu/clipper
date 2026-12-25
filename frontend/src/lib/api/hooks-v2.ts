"use client";

/**
 * React Query hooks for the v2 endpoints (ARCHITECTURE §16.8). Re-exported from `hooks.ts`.
 *
 * Public API (stable names — the editor imports them):
 *   Storyboard     useStoryboard(request | null, opts?)            → Query<Storyboard>
 *   Batch          useBatchCreateProjects(opts?)                    → Mutation<BatchProjectResult, BatchProjectCreate>
 *   Templates      useTemplates(opts?)                              → Query<BrandTemplateRead[]>
 *                  useTemplate(id, opts?)                           → Query<BrandTemplateRead>
 *                  useCreateTemplate(opts?)                         → Mutation<BrandTemplateRead, TemplateWrite>
 *                  useUpdateTemplate(opts?)                         → Mutation<BrandTemplateRead, { id, body: TemplateWrite }>
 *                  useDeleteTemplate(opts?)                         → Mutation<void, string /* id *\/>
 *                  useApplyTemplate(opts?)                          → Mutation<ClipRead[], ApplyTemplateRequest>
 *   Assets         useAssets(opts?)                                 → Query<AssetRead[]>
 *                  useUploadAsset()                                 → { state, start(file), cancel(), reset() }
 *                  useDeleteAsset(opts?)                            → Mutation<void, string /* id *\/>
 *   Fillers        useFillers(excludeProject?, opts?)               → Query<FillerOption[]>
 *   Publish texts  useGenerateClipPublishTexts(opts?)               → Mutation<ClipRead, { id, body?: PublishTextsRequest }>
 *                  useGenerateProjectPublishTexts(opts?)            → Mutation<JobRead, { id, body?: PublishTextsRequest }>
 *                  useSaveClipPublishTexts(opts?)                   → Mutation<ClipRead, { id, publish: PublishTexts }>
 *   Source ranges  useProjectsSourceRanges(projectIds)              → Map<projectId, SourceRangeMap[]> (shares ['project', id])
 *   Suggestions    useSuggestHook(opts?)                            → Mutation<SuggestHookResponse, string /* clip id *\/>
 *                  useSuggestZooms(opts?)                           → Mutation<ZoomEvent[], string /* clip id *\/>
 *                  useSmartReframe(opts?)                           → Mutation<ReframePlan, string /* clip id *\/>
 *                  useSuggestMotion(opts?)                          → Mutation<MotionSpec, string /* clip id *\/>
 *
 * Mutations accept `{ silent?: boolean }` like the v1 hooks (skip the global error toast).
 */
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { applyJobUpdate, setProject, upsertClip } from "./cache";
import { api, ApiError, type UploadProgress } from "./client";
import { apiV2, uploadAsset } from "./client-v2";
import { queryKeys } from "./keys";
import type {
  ApplyTemplateRequest,
  AssetRead,
  BatchProjectCreate,
  BrandTemplateRead,
  PublishTexts,
  PublishTextsRequest,
  SourceRangeMap,
  StoryboardRequest,
  TemplateWrite,
} from "./types";

interface MutationOpts {
  silent?: boolean;
}

interface QueryOpts {
  enabled?: boolean;
  refetchInterval?: number | false;
  staleTime?: number;
}

// =========================================================================== storyboard
/**
 * POST /api/sources/storyboard — thumbnails across the ORIGINAL video + chapters. Pass `null` to disable.
 * Cached per (url | upload_id, count); generating frames can take a while, so results never go stale.
 */
export function useStoryboard(request: StoryboardRequest | null, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.storyboard(request ?? {}),
    queryFn: ({ signal }) => apiV2.sources.storyboard(request as StoryboardRequest, signal),
    enabled: !!request && (!!request.url || !!request.upload_id) && (opts.enabled ?? true),
    staleTime: opts.staleTime ?? Infinity,
    gcTime: 30 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

/**
 * Work→original time maps of several projects (e.g. the clip library), read from the cached ProjectRead
 * (['project', id]). Projects not loaded yet are missing from the map (identity until they arrive).
 */
export function useProjectsSourceRanges(projectIds: readonly string[]): Map<string, SourceRangeMap[]> {
  const ids = useMemo(() => Array.from(new Set(projectIds)).sort(), [projectIds]);
  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: queryKeys.project(id),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.projects.get(id, signal),
      staleTime: 60_000,
    })),
  });
  const key = results.map((r) => r.dataUpdatedAt).join(",");
  return useMemo(() => {
    const map = new Map<string, SourceRangeMap[]>();
    results.forEach((r, i) => {
      if (r.data) map.set(ids[i], r.data.source_ranges ?? []);
    });
    return map;
    // results is a new array every render; `key` changes when any project data changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ids, key]);
}

// =========================================================================== batch projects
/** POST /api/projects/batch — one project per URL; per-URL failures come back in `errors`. */
export function useBatchCreateProjects({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (body: BatchProjectCreate) => apiV2.projects.batch(body),
    onSuccess: (result) => {
      for (const p of result.projects) setProject(qc, p);
      void qc.invalidateQueries({ queryKey: queryKeys.projectsAll() });
      void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() });
    },
  });
}

// =========================================================================== templates
export function useTemplates(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.templates(),
    queryFn: ({ signal }) => apiV2.templates.list(signal),
    staleTime: opts.staleTime ?? 30_000,
    enabled: opts.enabled,
    refetchInterval: opts.refetchInterval,
  });
}

export function useTemplate(id: string | null | undefined, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.template(id ?? ""),
    queryFn: ({ signal }) => apiV2.templates.get(id as string, signal),
    enabled: !!id && (opts.enabled ?? true),
    staleTime: opts.staleTime ?? 30_000,
    refetchInterval: opts.refetchInterval,
  });
}

function writeTemplate(qc: ReturnType<typeof useQueryClient>, tpl: BrandTemplateRead): void {
  qc.setQueryData(queryKeys.template(tpl.id), tpl);
  qc.setQueryData<BrandTemplateRead[]>(queryKeys.templates(), (list) => {
    if (!list) return list;
    const others = list.map((t) => (tpl.is_default && t.id !== tpl.id ? { ...t, is_default: false } : t));
    const idx = others.findIndex((t) => t.id === tpl.id);
    if (idx === -1) return [...others, tpl];
    const next = others.slice();
    next[idx] = tpl;
    return next;
  });
  void qc.invalidateQueries({ queryKey: queryKeys.templates() }, { cancelRefetch: false });
}

export function useCreateTemplate({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (body: TemplateWrite) => apiV2.templates.create(body),
    onSuccess: (tpl) => {
      writeTemplate(qc, tpl);
      if (tpl.is_default) void qc.invalidateQueries({ queryKey: queryKeys.settings() });
    },
  });
}

export function useUpdateTemplate({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, body }: { id: string; body: TemplateWrite }) => apiV2.templates.update(id, body),
    onSuccess: (tpl) => {
      writeTemplate(qc, tpl);
      void qc.invalidateQueries({ queryKey: queryKeys.settings() });
    },
  });
}

export function useDeleteTemplate({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (id: string) => apiV2.templates.remove(id),
    onSuccess: (_void, id) => {
      qc.removeQueries({ queryKey: queryKeys.template(id), exact: true });
      qc.setQueryData<BrandTemplateRead[]>(queryKeys.templates(), (list) => list?.filter((t) => t.id !== id));
      void qc.invalidateQueries({ queryKey: queryKeys.templates() });
      void qc.invalidateQueries({ queryKey: queryKeys.settings() });
    },
  });
}

/** POST /api/templates/apply — returns the updated clips (written to the cache). */
export function useApplyTemplate({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (body: ApplyTemplateRequest) => apiV2.templates.apply(body),
    onSuccess: (clips) => {
      for (const c of clips) upsertClip(qc, c);
    },
  });
}

// =========================================================================== fillers
/** Split-screen filler videos: built-in loops, uploaded video assets and other projects' imported media. */
export function useFillers(excludeProject: string | null = null, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.fillers(excludeProject),
    queryFn: ({ signal }) => apiV2.fillers.list(excludeProject, signal),
    staleTime: opts.staleTime ?? 30_000,
    enabled: opts.enabled,
    refetchInterval: opts.refetchInterval,
  });
}

// =========================================================================== assets
export function useAssets(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.assets(),
    queryFn: ({ signal }) => apiV2.assets.list(signal),
    staleTime: opts.staleTime ?? 30_000,
    enabled: opts.enabled,
    refetchInterval: opts.refetchInterval,
  });
}

export type AssetUploadState =
  | { status: "idle" }
  | { status: "uploading"; file: File; progress: UploadProgress }
  | { status: "done"; file: File; result: AssetRead }
  | { status: "error"; file: File; error: ApiError }
  | { status: "cancelled"; file: File };

/**
 * PUT /api/assets with real byte progress. `start(file)` resolves with the AssetRead (or null when
 * cancelled / failed — inspect `state`). The new asset is added to the ['assets'] cache.
 */
export function useUploadAsset() {
  const qc = useQueryClient();
  const [state, setState] = useState<AssetUploadState>({ status: "idle" });
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => controllerRef.current?.abort(), []);

  const start = useCallback(
    async (file: File): Promise<AssetRead | null> => {
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      setState({ status: "uploading", file, progress: { loaded: 0, total: file.size, fraction: 0 } });
      try {
        const result = await uploadAsset(
          file,
          (progress) => {
            if (controllerRef.current === controller) setState({ status: "uploading", file, progress });
          },
          controller.signal,
        );
        qc.setQueryData<AssetRead[]>(queryKeys.assets(), (list) => (list ? [...list, result] : list));
        void qc.invalidateQueries({ queryKey: queryKeys.assets() });
        void qc.invalidateQueries({ queryKey: queryKeys.fillersAll() });
        if (controllerRef.current === controller) setState({ status: "done", file, result });
        return result;
      } catch (err) {
        const error =
          err instanceof ApiError
            ? err
            : new ApiError({ code: "internal_error", message: String(err), recoverable: false, details: {} }, 0);
        if (controllerRef.current === controller) {
          setState(error.isCancelled ? { status: "cancelled", file } : { status: "error", file, error });
        }
        return null;
      } finally {
        if (controllerRef.current === controller) controllerRef.current = null;
      }
    },
    [qc],
  );

  const cancel = useCallback(() => controllerRef.current?.abort(), []);
  const reset = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setState({ status: "idle" });
  }, []);

  return { state, start, cancel, reset };
}

export function useDeleteAsset({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (id: string) => apiV2.assets.remove(id),
    onSuccess: (_void, id) => {
      qc.setQueryData<AssetRead[]>(queryKeys.assets(), (list) => list?.filter((a) => a.id !== id));
      void qc.invalidateQueries({ queryKey: queryKeys.assets() });
      void qc.invalidateQueries({ queryKey: queryKeys.fillersAll() });
    },
  });
}

// =========================================================================== publish texts
/** POST /api/clips/{id}/publish-texts — LLM generation for one clip (synchronous; returns the clip). */
export function useGenerateClipPublishTexts({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, body }: { id: string; body?: PublishTextsRequest }) => apiV2.clips.publishTexts(id, body),
    onSuccess: (clip) => {
      upsertClip(qc, clip);
    },
  });
}

/** POST /api/projects/{id}/publish-texts — background job (kind `publish_texts`) for every clip of a project. */
export function useGenerateProjectPublishTexts({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, body }: { id: string; body?: PublishTextsRequest }) => apiV2.projects.publishTexts(id, body),
    onSuccess: (job) => applyJobUpdate(qc, job),
  });
}

/** PATCH /api/clips/{id} with `publish` (user-edited texts). Marks the texts as edited. */
export function useSaveClipPublishTexts({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, publish }: { id: string; publish: PublishTexts }) =>
      api.clips.update(id, { publish: { ...publish, edited: true } }),
    onSuccess: (clip) => {
      upsertClip(qc, clip);
    },
  });
}

// =========================================================================== suggestions (not saved)
/** POST /api/clips/{id}/suggest-hook → { text, alternatives } (nothing is stored). */
export function useSuggestHook({ silent = false }: MutationOpts = {}) {
  return useMutation({
    meta: { silent },
    mutationFn: (clipId: string) => apiV2.clips.suggestHook(clipId),
  });
}

/** POST /api/clips/{id}/suggest-zooms → ZoomEvent[] in output time (nothing is stored). */
export function useSuggestZooms({ silent = false }: MutationOpts = {}) {
  return useMutation({
    meta: { silent },
    mutationFn: (clipId: string) => apiV2.clips.suggestZooms(clipId),
  });
}

/** POST /api/clips/{id}/smart-reframe → a fresh Smart Crop plan (cuts to the speaker in conversations; not saved). */
export function useSmartReframe({ silent = false }: MutationOpts = {}) {
  return useMutation({
    meta: { silent },
    mutationFn: (clipId: string) => apiV2.clips.smartReframe(clipId),
  });
}

/** POST /api/clips/{id}/suggest-motion → MotionSpec (AI keywords + call to action; nothing is stored). */
export function useSuggestMotion({ silent = false }: MutationOpts = {}) {
  return useMutation({
    meta: { silent },
    mutationFn: (clipId: string) => apiV2.clips.suggestMotion(clipId),
  });
}
