/**
 * v2 endpoints (ARCHITECTURE §16.8): storyboard, batch projects, brand templates, assets, publish texts,
 * hook/zoom suggestions. Same conventions as `client.ts` (`apiFetch`, `ApiError`).
 */
import { ApiError, apiFetch, buildUrl, networkError, parseErrorBody, type UploadProgress } from "./client";
import type {
  ApplyTemplateRequest,
  AssetRead,
  BatchProjectCreate,
  BatchProjectResult,
  BrandTemplateRead,
  ClipRead,
  FillerOption,
  JobRead,
  MotionSpec,
  PublishTextsRequest,
  ReframePlan,
  Storyboard,
  StoryboardRequest,
  SuggestHookResponse,
  TemplateWrite,
  ZoomEvent,
} from "./types";

const enc = encodeURIComponent;

export const apiV2 = {
  sources: {
    storyboard: (body: StoryboardRequest, signal?: AbortSignal) =>
      apiFetch<Storyboard>("/api/sources/storyboard", { method: "POST", body, signal }),
  },
  projects: {
    batch: (body: BatchProjectCreate) =>
      apiFetch<BatchProjectResult>("/api/projects/batch", { method: "POST", body }),
    publishTexts: (id: string, body: PublishTextsRequest = {}) =>
      apiFetch<JobRead>(`/api/projects/${enc(id)}/publish-texts`, { method: "POST", body }),
  },
  templates: {
    list: (signal?: AbortSignal) => apiFetch<BrandTemplateRead[]>("/api/templates", { signal }),
    get: (id: string, signal?: AbortSignal) => apiFetch<BrandTemplateRead>(`/api/templates/${enc(id)}`, { signal }),
    create: (body: TemplateWrite) => apiFetch<BrandTemplateRead>("/api/templates", { method: "POST", body }),
    update: (id: string, body: TemplateWrite) =>
      apiFetch<BrandTemplateRead>(`/api/templates/${enc(id)}`, { method: "PUT", body }),
    remove: (id: string) =>
      apiFetch<void>(`/api/templates/${enc(id)}`, { method: "DELETE", responseType: "none" }),
    apply: (body: ApplyTemplateRequest) =>
      apiFetch<ClipRead[]>("/api/templates/apply", { method: "POST", body }),
  },
  fillers: {
    list: (excludeProject?: string | null, signal?: AbortSignal) =>
      apiFetch<FillerOption[]>(
        excludeProject ? `/api/fillers?exclude_project=${enc(excludeProject)}` : "/api/fillers",
        { signal },
      ),
  },
  assets: {
    list: (signal?: AbortSignal) => apiFetch<AssetRead[]>("/api/assets", { signal }),
    remove: (id: string) => apiFetch<void>(`/api/assets/${enc(id)}`, { method: "DELETE", responseType: "none" }),
  },
  clips: {
    publishTexts: (id: string, body: PublishTextsRequest = {}) =>
      apiFetch<ClipRead>(`/api/clips/${enc(id)}/publish-texts`, { method: "POST", body }),
    suggestHook: (id: string) =>
      apiFetch<SuggestHookResponse>(`/api/clips/${enc(id)}/suggest-hook`, { method: "POST" }),
    suggestZooms: (id: string) => apiFetch<ZoomEvent[]>(`/api/clips/${enc(id)}/suggest-zooms`, { method: "POST" }),
    smartReframe: (id: string) => apiFetch<ReframePlan>(`/api/clips/${enc(id)}/smart-reframe`, { method: "POST" }),
    suggestMotion: (id: string) =>
      apiFetch<MotionSpec>(`/api/clips/${enc(id)}/suggest-motion`, { method: "POST" }),
  },
} as const;

/**
 * Upload an image/video asset with `PUT /api/assets?filename=` (raw body). Progress is the real number of
 * bytes sent (XMLHttpRequest). Abort via `signal` rejects with an ApiError whose code is "cancelled".
 */
export function uploadAsset(
  file: File,
  onProgress?: (p: UploadProgress) => void,
  signal?: AbortSignal,
): Promise<AssetRead> {
  return new Promise<AssetRead>((resolve, reject) => {
    const aborted = () =>
      new ApiError({ code: "cancelled", message: "Upload cancelled", recoverable: true, details: {} }, 0);
    if (signal?.aborted) {
      reject(aborted());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", buildUrl("/api/assets", { filename: file.name }));
    xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.responseType = "text";

    const onAbortSignal = () => xhr.abort();
    signal?.addEventListener("abort", onAbortSignal, { once: true });
    const cleanup = () => signal?.removeEventListener("abort", onAbortSignal);

    xhr.upload.onprogress = (ev: ProgressEvent) => {
      if (!onProgress) return;
      const total = ev.lengthComputable && ev.total > 0 ? ev.total : file.size;
      onProgress({ loaded: ev.loaded, total, fraction: total > 0 ? Math.min(1, ev.loaded / total) : 0 });
    };
    xhr.onload = () => {
      cleanup();
      let body: unknown = null;
      try {
        body = xhr.responseText ? (JSON.parse(xhr.responseText) as unknown) : null;
      } catch {
        body = xhr.responseText;
      }
      const ok = xhr.status >= 200 && xhr.status < 300;
      if (ok && typeof body === "object" && body !== null && !Array.isArray(body)) {
        resolve(body as AssetRead);
      } else if (ok) {
        reject(
          new ApiError(
            { code: "bad_response", message: "Unexpected response from backend", recoverable: false, details: {} },
            xhr.status,
          ),
        );
      } else {
        reject(parseErrorBody(xhr.status, body, xhr.statusText));
      }
    };
    xhr.onerror = () => {
      cleanup();
      reject(networkError());
    };
    xhr.onabort = () => {
      cleanup();
      reject(aborted());
    };
    xhr.send(file);
  });
}
