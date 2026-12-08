/**
 * Cache write helpers shared by mutations (hooks.ts) and WebSocket events (ws.tsx).
 * They patch entities in place inside list queries so live updates do not trigger refetch storms.
 */
import type { QueryClient } from "@tanstack/react-query";

import { queryKeys } from "./keys";
import type {
  ClipList,
  ClipRead,
  JobRead,
  JobStatus,
  LibraryClipParams,
  ProjectRead,
  ProjectSummary,
} from "./types";

const NO_CANCEL = { cancelRefetch: false } as const;

// --------------------------------------------------------------------------- jobs
/** Status of a job as currently known by any cached query (single job or lists). */
export function knownJobStatus(qc: QueryClient, id: string): JobStatus | undefined {
  const single = qc.getQueryData<JobRead>(queryKeys.job(id));
  if (single) return single.status;
  for (const [, list] of qc.getQueriesData<JobRead[]>({ queryKey: queryKeys.jobsAll() })) {
    const hit = list?.find((j) => j.id === id);
    if (hit) return hit.status;
  }
  return undefined;
}

/**
 * Write a job into the cache. Returns whether the job was present in at least one list
 * and whether its status changed compared to what was cached.
 */
export function upsertJob(qc: QueryClient, job: JobRead): { inList: boolean; statusChanged: boolean } {
  const prevStatus = knownJobStatus(qc, job.id);
  qc.setQueryData(queryKeys.job(job.id), job);
  let inList = false;
  qc.setQueriesData<JobRead[]>({ queryKey: queryKeys.jobsAll() }, (list) => {
    if (!list) return list;
    const idx = list.findIndex((j) => j.id === job.id);
    if (idx === -1) return list;
    inList = true;
    const next = list.slice();
    next[idx] = job;
    return next;
  });
  if (job.project_id) {
    qc.setQueryData<ProjectRead>(queryKeys.project(job.project_id), (p) =>
      p && (p.last_job_id === job.id || p.last_job?.id === job.id) ? { ...p, last_job: job } : p,
    );
  }
  return { inList, statusChanged: prevStatus !== job.status };
}

/** Upsert + list invalidation when membership/status may have changed (new job, status transition). */
export function applyJobUpdate(qc: QueryClient, job: JobRead): void {
  const { inList, statusChanged } = upsertJob(qc, job);
  if (!inList || statusChanged) {
    void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() }, NO_CANCEL);
  }
  if (!statusChanged || !job.project_id) return;
  const pid = job.project_id;
  void qc.invalidateQueries({ queryKey: queryKeys.project(pid) }, NO_CANCEL);
  if (job.status === "succeeded" || job.status === "needs_attention" || job.status === "failed") {
    if (job.kind === "pipeline" || job.kind === "reanalyze") {
      void qc.invalidateQueries({ queryKey: queryKeys.artifactsOf(pid) }, NO_CANCEL);
      invalidateProjectClips(qc, pid);
    } else {
      // preview / export jobs change clip media urls
      void qc.invalidateQueries({ queryKey: queryKeys.clipsAll() }, NO_CANCEL);
      void qc.invalidateQueries({ queryKey: ["clip"] }, NO_CANCEL);
    }
  }
}

// --------------------------------------------------------------------------- projects
function summaryOf(p: ProjectSummary): ProjectSummary {
  return {
    id: p.id,
    title: p.title,
    author: p.author,
    source_type: p.source_type,
    source_url: p.source_url,
    duration: p.duration,
    status: p.status,
    thumbnail_url: p.thumbnail_url,
    clip_count: p.clip_count,
    created_at: p.created_at,
    updated_at: p.updated_at,
    last_job_id: p.last_job_id,
  };
}

/** Patch a project summary into lists and the detail query. Returns true if found in a list. */
export function upsertProjectSummary(qc: QueryClient, summary: ProjectSummary): boolean {
  const s = summaryOf(summary);
  let inList = false;
  qc.setQueriesData<ProjectSummary[]>({ queryKey: queryKeys.projectsAll() }, (list) => {
    if (!list) return list;
    const idx = list.findIndex((p) => p.id === s.id);
    if (idx === -1) return list;
    inList = true;
    const next = list.slice();
    next[idx] = { ...next[idx], ...s };
    return next;
  });
  qc.setQueryData<ProjectRead>(queryKeys.project(s.id), (p) => (p ? { ...p, ...s } : p));
  return inList;
}

export function setProject(qc: QueryClient, project: ProjectRead): void {
  qc.setQueryData(queryKeys.project(project.id), project);
  upsertProjectSummary(qc, project);
  if (project.last_job) upsertJob(qc, project.last_job);
}

export function removeProject(qc: QueryClient, id: string): void {
  qc.removeQueries({ queryKey: queryKeys.project(id), exact: true });
  qc.removeQueries({ queryKey: queryKeys.artifactsOf(id) });
  qc.removeQueries({ queryKey: queryKeys.projectClipsAll(id) });
  qc.setQueriesData<ProjectSummary[]>({ queryKey: queryKeys.projectsAll() }, (list) =>
    list ? list.filter((p) => p.id !== id) : list,
  );
  void qc.invalidateQueries({ queryKey: queryKeys.libraryAll() }, NO_CANCEL);
  void qc.invalidateQueries({ queryKey: queryKeys.jobsAll() }, NO_CANCEL);
}

// --------------------------------------------------------------------------- clips
function isClipList(v: ClipRead[] | ClipList): v is ClipList {
  return !Array.isArray(v);
}

/** Status of a clip as currently known by any cached query (detail or lists). */
function knownClipStatus(qc: QueryClient, id: string): ClipRead["status"] | undefined {
  const single = qc.getQueryData<ClipRead>(queryKeys.clip(id));
  if (single) return single.status;
  for (const [, data] of qc.getQueriesData<ClipRead[] | ClipList>({ queryKey: queryKeys.clipsAll() })) {
    if (!data) continue;
    const hit = (Array.isArray(data) ? data : data.items).find((c) => c.id === id);
    if (hit) return hit.status;
  }
  return undefined;
}

/** Library list params encoded in a ['clips', 'library', params] key (undefined for other clip lists). */
function libraryParams(key: readonly unknown[]): LibraryClipParams | undefined {
  if (key[0] !== "clips" || key[1] !== "library") return undefined;
  const params = key[2];
  return typeof params === "object" && params !== null ? (params as LibraryClipParams) : {};
}

/**
 * Patch a clip into the detail query and every cached clip list. Returns true if found in a list.
 *
 * Library lists are filtered by status on the server: a clip whose new status no longer matches a list's
 * filter is dropped from it right away, and a status change invalidates the library so clips that now match
 * a filter appear (and totals/sort orders are recomputed by the server). Optimistic writes pass
 * `refetchLibrary: false` (the server has not applied the change yet) and refetch once it succeeded.
 */
export function upsertClip(
  qc: QueryClient,
  clip: ClipRead,
  { refetchLibrary = true }: { refetchLibrary?: boolean } = {},
): boolean {
  const prevStatus = knownClipStatus(qc, clip.id);
  qc.setQueryData(queryKeys.clip(clip.id), clip);
  let inList = false;
  for (const [key, data] of qc.getQueriesData<ClipRead[] | ClipList>({ queryKey: queryKeys.clipsAll() })) {
    if (!data) continue;
    const items: ClipRead[] = Array.isArray(data) ? data : data.items;
    const idx = items.findIndex((c) => c.id === clip.id);
    if (idx === -1) continue;
    inList = true;
    const filter = libraryParams(key)?.status;
    if (filter && filter !== clip.status && !Array.isArray(data)) {
      qc.setQueryData<ClipList>(key, {
        items: items.filter((c) => c.id !== clip.id),
        total: Math.max(0, data.total - 1),
      });
      continue;
    }
    const next = items.slice();
    next[idx] = clip;
    qc.setQueryData<ClipRead[] | ClipList>(key, Array.isArray(data) ? next : { ...data, items: next });
  }
  if (refetchLibrary && prevStatus !== undefined && prevStatus !== clip.status) {
    void qc.invalidateQueries({ queryKey: queryKeys.libraryAll() }, NO_CANCEL);
  }
  return inList;
}

export function removeClip(qc: QueryClient, id: string): void {
  qc.removeQueries({ queryKey: queryKeys.clip(id), exact: true });
  qc.setQueriesData<ClipRead[] | ClipList>({ queryKey: queryKeys.clipsAll() }, (data) => {
    if (!data) return data;
    if (isClipList(data)) {
      const items = data.items.filter((c) => c.id !== id);
      return items.length === data.items.length ? data : { items, total: Math.max(0, data.total - 1) };
    }
    return data.filter((c) => c.id !== id);
  });
}

export function invalidateProjectClips(qc: QueryClient, projectId: string): void {
  // The clip set changed (e.g. a re-analysis replaced the proposals): cached lists that nobody is showing may
  // reference deleted clips whose media is gone. Drop them so the next mount fetches fresh data instead of
  // briefly rendering stale cards (and requesting thumbnails that 404).
  qc.removeQueries({ queryKey: queryKeys.projectClipsAll(projectId), type: "inactive" });
  qc.removeQueries({ queryKey: queryKeys.libraryAll(), type: "inactive" });
  void qc.invalidateQueries({ queryKey: queryKeys.projectClipsAll(projectId) }, NO_CANCEL);
  void qc.invalidateQueries({ queryKey: queryKeys.libraryAll() }, NO_CANCEL);
  void qc.invalidateQueries({ queryKey: queryKeys.project(projectId) }, NO_CANCEL);
  void qc.invalidateQueries({ queryKey: queryKeys.projectsAll() }, NO_CANCEL);
}
