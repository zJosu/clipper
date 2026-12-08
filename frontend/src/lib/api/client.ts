/**
 * Typed HTTP client for the ClipStudio backend (ARCHITECTURE Appendix B).
 *
 * - `apiFetch` handles base URL, JSON encoding, query strings and error mapping to `ApiError`.
 * - `api` groups one function per endpoint; React Query hooks in `hooks.ts` wrap these.
 * - `uploadFile` streams a local file with real upload progress (XMLHttpRequest) and abort support.
 */
import type {
  AppSettings,
  BatchExportRequest,
  Capabilities,
  ClipCreate,
  ClipList,
  ClipRead,
  ClipSort,
  ClipUpdate,
  ContentTypeOption,
  ErrorInfo,
  ExportRequest,
  FontInfo,
  HealthResponse,
  JobListParams,
  JobRead,
  LibraryClipParams,
  ProbeResponse,
  ProjectCreate,
  ProjectListParams,
  ProjectRead,
  ProjectSummary,
  ProjectUpdate,
  ReanalyzeRequest,
  RegenerateSubtitlesRequest,
  SceneList,
  SubtitlePresets,
  Transcript,
  UploadRead,
  Waveform,
} from "./types";

// --------------------------------------------------------------------------- base URL
const DEFAULT_API_URL = "http://127.0.0.1:8000";

export const API_BASE_URL: string = (process.env.NEXT_PUBLIC_API_URL || DEFAULT_API_URL).replace(/\/+$/, "");

/** WebSocket endpoint derived from the API base URL (http→ws, https→wss). */
export function wsUrl(): string {
  return `${API_BASE_URL.replace(/^http/i, "ws")}/api/ws`;
}

/**
 * Turn a backend media path (`/api/media/...`, as returned in `thumbnail_url`, `preview_url`, …)
 * into an absolute URL. Absolute URLs (e.g. YouTube thumbnails) are returned unchanged.
 */
export function mediaUrl(path: string): string;
export function mediaUrl(path: string | null | undefined): string | null;
export function mediaUrl(path: string | null | undefined): string | null {
  if (!path) return null;
  if (/^(https?:|blob:|data:)/i.test(path)) return path;
  return `${API_BASE_URL}${path.startsWith("/") ? "" : "/"}${path}`;
}

/** Download URL for a clip's subtitles. */
export function subtitlesUrl(clipId: string, format: "srt" | "ass"): string {
  return `${API_BASE_URL}/api/clips/${encodeURIComponent(clipId)}/subtitles.${format}`;
}

// --------------------------------------------------------------------------- errors
export class ApiError extends Error implements ErrorInfo {
  readonly code: ErrorInfo["code"];
  readonly recoverable: boolean;
  readonly details: Record<string, unknown>;
  /** HTTP status; 0 for network failures / aborted requests. */
  readonly status: number;

  constructor(info: ErrorInfo, status: number) {
    super(info.message);
    this.name = "ApiError";
    this.code = info.code;
    this.recoverable = info.recoverable;
    this.details = info.details;
    this.status = status;
  }

  /** The backend could not be reached at all. */
  get isNetworkError(): boolean {
    return this.code === "network_error";
  }

  get isNotFound(): boolean {
    return this.status === 404 || this.code === "not_found";
  }

  get isCancelled(): boolean {
    return this.code === "cancelled";
  }
}

export function isApiError(err: unknown): err is ApiError {
  return err instanceof ApiError;
}

/** Normalize anything thrown into an ErrorInfo-like object for display. */
export function toErrorInfo(err: unknown): ErrorInfo {
  if (err instanceof ApiError) {
    return { code: err.code, message: err.message, recoverable: err.recoverable, details: err.details };
  }
  if (err instanceof Error) {
    return { code: "internal_error", message: err.message, recoverable: false, details: {} };
  }
  return { code: "internal_error", message: "Unexpected error", recoverable: false, details: {} };
}

export function networkError(): ApiError {
  return new ApiError(
    {
      code: "network_error",
      message: "Backend not reachable",
      recoverable: true,
      details: { base_url: API_BASE_URL },
    },
    0,
  );
}

function abortedError(): ApiError {
  return new ApiError({ code: "cancelled", message: "Request cancelled", recoverable: true, details: {} }, 0);
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Map an error response body (ErrorResponse, FastAPI `{detail}`, or anything else) to ApiError. */
export function parseErrorBody(status: number, body: unknown, statusText = ""): ApiError {
  if (isRecord(body) && isRecord(body.error) && typeof body.error.code === "string") {
    const e = body.error;
    return new ApiError(
      {
        code: e.code as string,
        message: typeof e.message === "string" && e.message ? e.message : `Request failed (${status})`,
        recoverable: e.recoverable === true,
        details: isRecord(e.details) ? e.details : {},
      },
      status,
    );
  }
  if (isRecord(body) && "detail" in body) {
    // FastAPI default shapes: {"detail": "msg"} or {"detail": [{loc, msg, type}, ...]}
    const detail = body.detail;
    let message = `Request failed (${status})`;
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail) && detail.length > 0) {
      message = detail
        .map((d) => {
          if (!isRecord(d)) return String(d);
          const loc = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
          return loc ? `${loc}: ${String(d.msg ?? "")}` : String(d.msg ?? "");
        })
        .join("; ");
    }
    return new ApiError(
      {
        code: status === 422 ? "validation_error" : status === 404 ? "not_found" : "http_error",
        message,
        recoverable: false,
        details: { detail },
      },
      status,
    );
  }
  return new ApiError(
    {
      code: status === 404 ? "not_found" : "http_error",
      message: statusText ? `${status} ${statusText}` : `Request failed (${status})`,
      recoverable: status >= 500,
      details: typeof body === "string" && body ? { body: body.slice(0, 2000) } : {},
    },
    status,
  );
}

// --------------------------------------------------------------------------- fetch wrapper
export type QueryScalar = string | number | boolean | null | undefined;
/** Arrays are sent as repeated parameters (`?status=a&status=b`), as FastAPI expects for list queries. */
export type QueryValue = QueryScalar | readonly QueryScalar[];

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  /** JSON-serialized unless it is a BodyInit (Blob, FormData, …). */
  body?: unknown;
  query?: Record<string, QueryValue> | object;
  signal?: AbortSignal;
  /** Response parsing (default "json"; 204 always yields undefined). */
  responseType?: "json" | "text" | "none";
  headers?: Record<string, string>;
}

export function buildUrl(path: string, query?: Record<string, QueryValue> | object): string {
  const url = `${API_BASE_URL}${path}`;
  if (!query) return url;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query as Record<string, QueryValue>) as [string, QueryValue][]) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item === undefined || item === null || item === "") continue;
      params.append(key, String(item));
    }
  }
  const qs = params.toString();
  return qs ? `${url}?${qs}` : url;
}

function isBodyInit(body: unknown): body is BodyInit {
  return (
    typeof body === "string" ||
    (typeof Blob !== "undefined" && body instanceof Blob) ||
    (typeof FormData !== "undefined" && body instanceof FormData) ||
    (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) ||
    body instanceof ArrayBuffer
  );
}

async function readBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  const ct = res.headers.get("content-type") ?? "";
  if (ct.includes("json")) {
    try {
      return JSON.parse(text) as unknown;
    } catch {
      return text;
    }
  }
  return text;
}

export async function apiFetch<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, query, signal, responseType = "json" } = opts;
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  let payload: BodyInit | undefined;
  if (body !== undefined) {
    if (isBodyInit(body)) {
      payload = body;
    } else {
      payload = JSON.stringify(body);
      headers["Content-Type"] = "application/json";
    }
  }

  let res: Response;
  try {
    res = await fetch(buildUrl(path, query), { method, headers, body: payload, signal });
  } catch (err) {
    if (signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) throw abortedError();
    throw networkError();
  }

  if (!res.ok) {
    let parsed: unknown = null;
    try {
      parsed = await readBody(res);
    } catch {
      /* body unreadable: fall through with null */
    }
    throw parseErrorBody(res.status, parsed, res.statusText);
  }

  if (res.status === 204 || responseType === "none") return undefined as T;
  if (responseType === "text") return (await res.text()) as T;
  const data = await readBody(res);
  if (typeof data === "string") {
    throw new ApiError(
      { code: "bad_response", message: "Unexpected response from backend", recoverable: false, details: {} },
      res.status,
    );
  }
  return data as T;
}

// --------------------------------------------------------------------------- endpoints
const enc = encodeURIComponent;

export const api = {
  system: {
    health: (signal?: AbortSignal) => apiFetch<HealthResponse>("/api/system/health", { signal }),
    capabilities: (signal?: AbortSignal) => apiFetch<Capabilities>("/api/system/capabilities", { signal }),
  },
  settings: {
    get: (signal?: AbortSignal) => apiFetch<AppSettings>("/api/settings", { signal }),
    update: (settings: AppSettings) => apiFetch<AppSettings>("/api/settings", { method: "PUT", body: settings }),
  },
  meta: {
    contentTypes: (signal?: AbortSignal) => apiFetch<ContentTypeOption[]>("/api/meta/content-types", { signal }),
    subtitlePresets: (signal?: AbortSignal) => apiFetch<SubtitlePresets>("/api/subtitles/presets", { signal }),
    fonts: (signal?: AbortSignal) => apiFetch<FontInfo[]>("/api/fonts", { signal }),
  },
  sources: {
    probe: (url: string, signal?: AbortSignal) =>
      apiFetch<ProbeResponse>("/api/sources/probe", { method: "POST", body: { url }, signal }),
  },
  projects: {
    list: (params: ProjectListParams = {}, signal?: AbortSignal) =>
      apiFetch<ProjectSummary[]>("/api/projects", { query: params, signal }),
    get: (id: string, signal?: AbortSignal) => apiFetch<ProjectRead>(`/api/projects/${enc(id)}`, { signal }),
    create: (body: ProjectCreate) => apiFetch<ProjectRead>("/api/projects", { method: "POST", body }),
    update: (id: string, body: ProjectUpdate) =>
      apiFetch<ProjectRead>(`/api/projects/${enc(id)}`, { method: "PATCH", body }),
    remove: (id: string) => apiFetch<void>(`/api/projects/${enc(id)}`, { method: "DELETE", responseType: "none" }),
    reanalyze: (id: string, body: ReanalyzeRequest) =>
      apiFetch<JobRead>(`/api/projects/${enc(id)}/reanalyze`, { method: "POST", body }),
    transcript: (id: string, signal?: AbortSignal) =>
      apiFetch<Transcript>(`/api/projects/${enc(id)}/transcript`, { signal }),
    scenes: (id: string, signal?: AbortSignal) => apiFetch<SceneList>(`/api/projects/${enc(id)}/scenes`, { signal }),
    waveform: (id: string, signal?: AbortSignal) =>
      apiFetch<Waveform>(`/api/projects/${enc(id)}/waveform`, { signal }),
    clips: (id: string, sort?: ClipSort, signal?: AbortSignal) =>
      apiFetch<ClipRead[]>(`/api/projects/${enc(id)}/clips`, { query: { sort }, signal }),
    createClip: (id: string, body: ClipCreate) =>
      apiFetch<ClipRead>(`/api/projects/${enc(id)}/clips`, { method: "POST", body }),
  },
  clips: {
    get: (id: string, signal?: AbortSignal) => apiFetch<ClipRead>(`/api/clips/${enc(id)}`, { signal }),
    update: (id: string, body: ClipUpdate) => apiFetch<ClipRead>(`/api/clips/${enc(id)}`, { method: "PATCH", body }),
    remove: (id: string) => apiFetch<void>(`/api/clips/${enc(id)}`, { method: "DELETE", responseType: "none" }),
    regenerateSubtitles: (id: string, body: RegenerateSubtitlesRequest = {}) =>
      apiFetch<ClipRead>(`/api/clips/${enc(id)}/subtitles/regenerate`, { method: "POST", body }),
    renderPreview: (id: string) => apiFetch<JobRead>(`/api/clips/${enc(id)}/preview`, { method: "POST" }),
    export: (id: string, body: ExportRequest = {}) =>
      apiFetch<JobRead>(`/api/clips/${enc(id)}/export`, { method: "POST", body }),
    subtitlesText: (id: string, format: "srt" | "ass", signal?: AbortSignal) =>
      apiFetch<string>(`/api/clips/${enc(id)}/subtitles.${format}`, { responseType: "text", signal }),
  },
  exports: {
    batch: (body: BatchExportRequest) => apiFetch<JobRead>("/api/exports/batch", { method: "POST", body }),
  },
  library: {
    clips: (params: LibraryClipParams = {}, signal?: AbortSignal) =>
      apiFetch<ClipList>("/api/library/clips", { query: params, signal }),
  },
  jobs: {
    list: (params: JobListParams = {}, signal?: AbortSignal) =>
      apiFetch<JobRead[]>("/api/jobs", { query: params, signal }),
    get: (id: string, signal?: AbortSignal) => apiFetch<JobRead>(`/api/jobs/${enc(id)}`, { signal }),
    cancel: (id: string) => apiFetch<JobRead>(`/api/jobs/${enc(id)}/cancel`, { method: "POST" }),
    retry: (id: string) => apiFetch<JobRead>(`/api/jobs/${enc(id)}/retry`, { method: "POST" }),
    /** Continue a paused job without the LLM (signals-only selection). */
    continue: (id: string) => apiFetch<JobRead>(`/api/jobs/${enc(id)}/continue`, { method: "POST" }),
  },
} as const;

// --------------------------------------------------------------------------- uploads
export interface UploadProgress {
  /** bytes sent so far */
  loaded: number;
  /** total bytes (file size) */
  total: number;
  /** 0-1 */
  fraction: number;
}

/**
 * Upload a local file with `PUT /api/uploads?filename=` (raw body, streamed by the browser).
 * Progress is the real number of bytes sent, reported by XMLHttpRequest. Abort via `signal`
 * rejects with an ApiError whose code is "cancelled".
 */
export function uploadFile(
  file: File,
  onProgress?: (p: UploadProgress) => void,
  signal?: AbortSignal,
): Promise<UploadRead> {
  return new Promise<UploadRead>((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortedError());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", buildUrl("/api/uploads", { filename: file.name }));
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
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
      if (xhr.status >= 200 && xhr.status < 300 && isRecord(body)) {
        resolve(body as unknown as UploadRead);
      } else if (xhr.status >= 200 && xhr.status < 300) {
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
      reject(abortedError());
    };

    xhr.send(file);
  });
}
