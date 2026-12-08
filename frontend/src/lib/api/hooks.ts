"use client";

/**
 * React Query hooks for every endpoint of ARCHITECTURE Appendix B.
 *
 * Queries take an optional `QueryOpts` ({ enabled, refetchInterval, staleTime }).
 * Mutations take entity ids in their variables so one hook instance can act on any entity
 * (e.g. `useUpdateClip().mutate({ id, patch })`). Successful mutations write their result to the
 * cache and invalidate dependent lists; WebSocket events keep everything fresh afterwards.
 */
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { useWsIsOpen } from "@/lib/ws";

import { applyJobUpdate, invalidateProjectClips, removeClip, removeProject, setProject, upsertClip } from "./cache";
import { api, ApiError, uploadFile, type UploadProgress } from "./client";
import { isJobActive } from "./constants";
import { queryKeys } from "./keys";
import type {
  AppSettings,
  BatchExportRequest,
  ClipCreate,
  ClipRead,
  ClipSort,
  ClipUpdate,
  ExportSettings,
  JobListParams,
  JobRead,
  LibraryClipParams,
  ProjectCreate,
  ProjectListParams,
  ProjectRead,
  ProjectUpdate,
  ReanalyzeRequest,
  UploadRead,
} from "./types";

declare module "@tanstack/react-query" {
  interface Register {
    mutationMeta: {
      /** Skip the global error toast (the caller renders the error itself). */
      silent?: boolean;
    };
  }
}

/** Options accepted by every mutation hook. */
export interface MutationOpts {
  /** Do not show the global error toast; handle `mutation.error` in the UI instead. */
  silent?: boolean;
}

export interface QueryOpts {
  enabled?: boolean;
  /** ms, or false. Note: job queries poll automatically while the WebSocket is down. */
  refetchInterval?: number | false;
  staleTime?: number;
}

/** Poll interval for active jobs when live updates are unavailable. */
const FALLBACK_POLL_MS = 2_000;

// =========================================================================== system / settings / meta
export function useHealth(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.health(),
    queryFn: ({ signal }) => api.system.health(signal),
    retry: false,
    ...opts,
  });
}

export function useCapabilities(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.capabilities(),
    queryFn: ({ signal }) => api.system.capabilities(signal),
    staleTime: 30_000,
    ...opts,
  });
}

export function useSettings(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.settings(),
    queryFn: ({ signal }) => api.settings.get(signal),
    staleTime: 60_000,
    ...opts,
  });
}

export function useUpdateSettings({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (settings: AppSettings) => api.settings.update(settings),
    onSuccess: (data) => {
      qc.setQueryData(queryKeys.settings(), data);
      void qc.invalidateQueries({ queryKey: queryKeys.capabilities() });
      // the default template is mirrored in BrandTemplateRead.is_default
      void qc.invalidateQueries({ queryKey: queryKeys.templates() });
    },
  });
}

export function useContentTypes(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.contentTypes(),
    queryFn: ({ signal }) => api.meta.contentTypes(signal),
    staleTime: Infinity,
    ...opts,
  });
}

export function useSubtitlePresets(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.subtitlePresets(),
    queryFn: ({ signal }) => api.meta.subtitlePresets(signal),
    staleTime: Infinity,
    ...opts,
  });
}

export function useFonts(opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.fonts(),
    queryFn: ({ signal }) => api.meta.fonts(signal),
    staleTime: Infinity,
    ...opts,
  });
}

// =========================================================================== sources / uploads
/** POST /api/sources/probe — metadata + rights assessment for a URL. Silent by default (render errors inline). */
export function useProbeSource({ silent = true }: MutationOpts = {}) {
  return useMutation({
    meta: { silent },
    mutationKey: ["probe"],
    mutationFn: ({ url, signal }: { url: string; signal?: AbortSignal }) => api.sources.probe(url, signal),
  });
}

export type UploadState =
  | { status: "idle" }
  | { status: "uploading"; file: File; progress: UploadProgress }
  | { status: "done"; file: File; result: UploadRead }
  | { status: "error"; file: File; error: ApiError }
  | { status: "cancelled"; file: File };

/**
 * Upload a local file with real byte progress. `start(file)` resolves with the UploadRead
 * (or null when cancelled / failed — inspect `state`). `cancel()` aborts the transfer.
 */
export function useUploadFile() {
  const [state, setState] = useState<UploadState>({ status: "idle" });
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => controllerRef.current?.abort(), []);

  const start = useCallback(async (file: File): Promise<UploadRead | null> => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setState({ status: "uploading", file, progress: { loaded: 0, total: file.size, fraction: 0 } });
    try {
      const result = await uploadFile(
        file,
        (progress) => {
          if (controllerRef.current === controller) setState({ status: "uploading", file, progress });
        },
        controller.signal,
      );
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
  }, []);

  const cancel = useCallback(() => controllerRef.current?.abort(), []);
  const reset = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setState({ status: "idle" });
  }, []);

  return { state, start, cancel, reset };
}

// =========================================================================== projects
export function useProjects(params: ProjectListParams = {}, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.projects(params),
    queryFn: ({ signal }) => api.projects.list(params, signal),
    placeholderData: keepPreviousData,
    ...opts,
  });
}

export function useProject(id: string | undefined, opts: QueryOpts = {}): UseQueryResult<ProjectRead, Error> {
  const wsOpen = useWsIsOpen();
  return useQuery({
    queryKey: queryKeys.project(id ?? ""),
    queryFn: ({ signal }) => api.projects.get(id as string, signal),
    enabled: !!id && (opts.enabled ?? true),
    staleTime: opts.staleTime,
    refetchInterval:
      opts.refetchInterval ??
      ((query) => {
        const job = query.state.data?.last_job;
        return !wsOpen && job && isJobActive(job.status) ? FALLBACK_POLL_MS : false;
      }),
  });
}

export function useCreateProject({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (body: ProjectCreate) => api.projects.create(body),
    onSuccess: (project) => {
      setProject(qc, project);
      void qc.invalidateQueries({ queryKey: queryKeys.projectsAll() });
      void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() });
    },
  });
}

export function useUpdateProject({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, patch }: { id: string; patch: ProjectUpdate }) => api.projects.update(id, patch),
    onSuccess: (project) => {
      setProject(qc, project);
      void qc.invalidateQueries({ queryKey: queryKeys.libraryAll() });
    },
  });
}

export function useDeleteProject({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (id: string) => api.projects.remove(id),
    onSuccess: (_void, id) => {
      removeProject(qc, id);
      void qc.invalidateQueries({ queryKey: queryKeys.projectsAll() });
    },
  });
}

export function useReanalyzeProject({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, body }: { id: string; body: ReanalyzeRequest }) => api.projects.reanalyze(id, body),
    onSuccess: (job, { id }) => {
      applyJobUpdate(qc, job);
      void qc.invalidateQueries({ queryKey: queryKeys.project(id) });
      void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() });
    },
  });
}

/** Transcript of a project (404 → ApiError.isNotFound when not generated yet). */
export function useTranscript(projectId: string | undefined, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.artifact(projectId ?? "", "transcript"),
    queryFn: ({ signal }) => api.projects.transcript(projectId as string, signal),
    enabled: !!projectId && (opts.enabled ?? true),
    staleTime: opts.staleTime ?? 5 * 60_000,
    refetchInterval: opts.refetchInterval,
  });
}

export function useScenes(projectId: string | undefined, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.artifact(projectId ?? "", "scenes"),
    queryFn: ({ signal }) => api.projects.scenes(projectId as string, signal),
    enabled: !!projectId && (opts.enabled ?? true),
    staleTime: opts.staleTime ?? 5 * 60_000,
    refetchInterval: opts.refetchInterval,
  });
}

export function useWaveform(projectId: string | undefined, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.artifact(projectId ?? "", "waveform"),
    queryFn: ({ signal }) => api.projects.waveform(projectId as string, signal),
    enabled: !!projectId && (opts.enabled ?? true),
    staleTime: opts.staleTime ?? 5 * 60_000,
    refetchInterval: opts.refetchInterval,
  });
}

// =========================================================================== clips
export function useProjectClips(projectId: string | undefined, sort?: ClipSort, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.projectClips(projectId ?? "", sort),
    queryFn: ({ signal }) => api.projects.clips(projectId as string, sort, signal),
    enabled: !!projectId && (opts.enabled ?? true),
    placeholderData: keepPreviousData,
    staleTime: opts.staleTime,
    refetchInterval: opts.refetchInterval,
  });
}

export function useLibraryClips(params: LibraryClipParams = {}, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.library(params),
    queryFn: ({ signal }) => api.library.clips(params, signal),
    placeholderData: keepPreviousData,
    ...opts,
  });
}

export function useClip(id: string | undefined, opts: QueryOpts = {}) {
  return useQuery({
    queryKey: queryKeys.clip(id ?? ""),
    queryFn: ({ signal }) => api.clips.get(id as string, signal),
    enabled: !!id && (opts.enabled ?? true),
    staleTime: opts.staleTime,
    refetchInterval: opts.refetchInterval,
  });
}

/** POST /api/projects/{id}/clips — manual clip by timestamps (enqueues a preview render). */
export function useCreateClip({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ projectId, body }: { projectId: string; body: ClipCreate }) =>
      api.projects.createClip(projectId, body),
    onSuccess: (clip) => {
      upsertClip(qc, clip);
      invalidateProjectClips(qc, clip.project_id);
      void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() });
    },
  });
}

/**
 * PATCH /api/clips/{id}. With `optimistic: true` the patch is applied to the cached clip immediately
 * and rolled back on error (useful for toggles like status / reviewed).
 */
export function useUpdateClip({ optimistic = false, silent = false }: MutationOpts & { optimistic?: boolean } = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, patch }: { id: string; patch: ClipUpdate }) => api.clips.update(id, patch),
    onMutate: async ({ id, patch }) => {
      if (!optimistic) return { previous: undefined as ClipRead | undefined };
      await qc.cancelQueries({ queryKey: queryKeys.clip(id) });
      const previous = qc.getQueryData<ClipRead>(queryKeys.clip(id));
      if (previous) {
        const defined = Object.fromEntries(Object.entries(patch).filter(([, v]) => v !== undefined && v !== null));
        // no library refetch yet: the server has not applied the change (onSuccess refetches)
        upsertClip(qc, { ...previous, ...defined } as ClipRead, { refetchLibrary: false });
      }
      return { previous };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.previous) upsertClip(qc, ctx.previous);
    },
    onSuccess: (clip, { patch }) => {
      const inList = upsertClip(qc, clip);
      if (!inList) invalidateProjectClips(qc, clip.project_id);
      // library lists are filtered/sorted by status on the server: refetch them once the change is stored
      else if (patch.status != null) {
        void qc.invalidateQueries({ queryKey: queryKeys.libraryAll() }, { cancelRefetch: false });
      }
    },
  });
}

export function useDeleteClip({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id }: { id: string; projectId?: string }) => api.clips.remove(id),
    onSuccess: (_void, { id, projectId }) => {
      removeClip(qc, id);
      if (projectId) invalidateProjectClips(qc, projectId);
    },
  });
}

/** Rebuild the subtitle track from the transcript (optionally translated with the local LLM). */
export function useRegenerateSubtitles({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, language }: { id: string; language?: string | null }) =>
      api.clips.regenerateSubtitles(id, { language: language ?? null }),
    onSuccess: (clip) => {
      upsertClip(qc, clip);
    },
  });
}

/** POST /api/clips/{id}/preview → render job. */
export function useRenderPreview({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (id: string) => api.clips.renderPreview(id),
    onSuccess: (job) => applyJobUpdate(qc, job),
  });
}

/** POST /api/clips/{id}/export → export job (409 not_reviewed when the clip is not reviewed). */
export function useExportClip({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: ({ id, settings }: { id: string; settings?: ExportSettings | null }) =>
      api.clips.export(id, { settings: settings ?? null }),
    onSuccess: (job) => applyJobUpdate(qc, job),
  });
}

export function useBatchExport({ silent = false }: MutationOpts = {}) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (body: BatchExportRequest) => api.exports.batch(body),
    onSuccess: (job) => applyJobUpdate(qc, job),
  });
}

// =========================================================================== jobs
export function useJobs(params: JobListParams = {}, opts: QueryOpts = {}) {
  const wsOpen = useWsIsOpen();
  return useQuery({
    queryKey: queryKeys.jobs(params),
    queryFn: ({ signal }) => api.jobs.list(params, signal),
    enabled: opts.enabled,
    staleTime: opts.staleTime,
    refetchInterval:
      opts.refetchInterval ??
      ((query) => (!wsOpen && query.state.data?.some((j) => isJobActive(j.status)) ? FALLBACK_POLL_MS : false)),
  });
}

export function useJob(id: string | undefined | null, opts: QueryOpts = {}) {
  const wsOpen = useWsIsOpen();
  return useQuery({
    queryKey: queryKeys.job(id ?? ""),
    queryFn: ({ signal }) => api.jobs.get(id as string, signal),
    enabled: !!id && (opts.enabled ?? true),
    staleTime: opts.staleTime,
    refetchInterval:
      opts.refetchInterval ??
      ((query) => {
        const job = query.state.data;
        return !wsOpen && job && isJobActive(job.status) ? FALLBACK_POLL_MS : false;
      }),
  });
}

function useJobAction(action: (id: string) => Promise<JobRead>, { silent = false }: MutationOpts) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent },
    mutationFn: (id: string) => action(id),
    onSuccess: (job) => applyJobUpdate(qc, job),
  });
}

export function useCancelJob(opts: MutationOpts = {}) {
  return useJobAction(api.jobs.cancel, opts);
}

export function useRetryJob(opts: MutationOpts = {}) {
  return useJobAction(api.jobs.retry, opts);
}

/** Continue a job paused on a recoverable LLM error without the LLM (signals-only selection). */
export function useContinueJob(opts: MutationOpts = {}) {
  return useJobAction(api.jobs.continue, opts);
}

// =========================================================================== v2 (ARCHITECTURE §16.8)
export * from "./hooks-v2";
