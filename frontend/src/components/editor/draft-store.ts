/**
 * Local draft of a clip with debounced autosave (PATCH /api/clips/{id} with only the changed fields).
 *
 * - `update` marks a field dirty; after `debounceMs` without edits the dirty fields are sent.
 * - Fields being saved ("inflight") and dirty fields are never overwritten by server data (WebSocket updates or
 *   the PATCH response); every other field follows the server (e.g. subtitles rebuilt after a trim).
 * - `setLocal` changes the draft for display without saving (server-derived values recomputed locally).
 * - `flush()` saves immediately and resolves when everything is persisted (or false on error).
 * - External store (subscribe/getState) for useSyncExternalStore.
 */
import { ApiError } from "@/lib/api/client";
import type { ClipRead, ClipUpdate } from "@/lib/api/types";

import { MIN_CLIP_S } from "./editor-utils";

export const DRAFT_FIELDS = [
  "start",
  "end",
  "title",
  "description",
  "category",
  "status",
  "reframe",
  "subtitles_enabled",
  "subtitle_style",
  "subtitle_track",
  "volume",
  "export_settings",
  "reviewed",
  "creator_notes",
  "attribution_text",
  "hashtags",
] as const satisfies ReadonlyArray<keyof ClipUpdate & keyof ClipRead>;

export type DraftField = (typeof DRAFT_FIELDS)[number];
export type ClipDraft = Pick<ClipRead, DraftField>;
export type SaveStatus = "idle" | "pending" | "saving" | "saved" | "error";

export interface DraftState {
  draft: ClipDraft;
  /** last server snapshot */
  base: ClipRead;
  dirty: ReadonlySet<DraftField>;
  inflight: ReadonlySet<DraftField>;
  status: SaveStatus;
  error: ApiError | null;
  savedAt: number | null;
}

export interface DraftStoreDeps {
  save: (id: string, patch: ClipUpdate) => Promise<ClipRead>;
  onSaved: (clip: ClipRead) => void;
  /** source duration (s) for range validation */
  sourceDuration: number | null;
  debounceMs?: number;
}

export function pickDraft(clip: ClipRead): ClipDraft {
  const out = {} as Record<DraftField, unknown>;
  for (const f of DRAFT_FIELDS) out[f] = clip[f];
  return out as ClipDraft;
}

function sameJson(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Client-side validation of the fields about to be saved (mirrors the Pydantic / endpoint checks). */
export function validateDraft(d: ClipDraft, fields: readonly DraftField[], sourceDuration: number | null): string | null {
  const has = (f: DraftField) => fields.includes(f);
  if (has("start") || has("end")) {
    if (!(d.start >= 0)) return "The clip start must be at or after 0:00";
    if (!(d.end > d.start)) return "The clip end must be after its start";
    if (d.end - d.start < MIN_CLIP_S) return `Clips must last at least ${MIN_CLIP_S}s`;
    if (sourceDuration !== null && d.end > sourceDuration + 0.05) return "The clip ends after the end of the video";
  }
  if (has("title") && d.title.length > 200) return "The title is limited to 200 characters";
  if (has("volume") && !(d.volume >= 0 && d.volume <= 3)) return "Volume must be between 0% and 300%";
  if (has("subtitle_track") && d.subtitle_track) {
    const bad = d.subtitle_track.cues.find((c) => !(c.end > c.start));
    if (bad) return `Caption ${bad.id} ends before it starts`;
  }
  if (has("creator_notes") && d.creator_notes.length > 10000) return "Creator notes are limited to 10,000 characters";
  if (has("attribution_text") && d.attribution_text.length > 4000) return "Attribution is limited to 4,000 characters";
  return null;
}

type Listener = () => void;

export class ClipDraftStore {
  private state: DraftState;
  private readonly listeners = new Set<Listener>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inflightPromise: Promise<boolean> | null = null;
  private suspended = 0;
  private readonly deps: DraftStoreDeps;

  constructor(clip: ClipRead, deps: DraftStoreDeps) {
    this.deps = deps;
    this.state = {
      draft: pickDraft(clip),
      base: clip,
      dirty: new Set(),
      inflight: new Set(),
      status: "idle",
      error: null,
      savedAt: null,
    };
  }

  // ------------------------------------------------------------------ store
  subscribe = (fn: Listener): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  getState = (): DraftState => this.state;

  get clipId(): string {
    return this.state.base.id;
  }

  get isDirty(): boolean {
    return this.state.dirty.size > 0 || this.state.inflight.size > 0;
  }

  private commit(next: DraftState): void {
    this.state = next;
    for (const fn of this.listeners) fn();
  }

  // ------------------------------------------------------------------ edits
  update<K extends DraftField>(field: K, value: ClipDraft[K] | ((prev: ClipDraft[K]) => ClipDraft[K])): void {
    const s = this.state;
    const prev = s.draft[field];
    const next = typeof value === "function" ? (value as (p: ClipDraft[K]) => ClipDraft[K])(prev) : value;
    if (sameJson(prev, next)) return;
    const dirty = new Set(s.dirty);
    dirty.add(field);
    this.commit({ ...s, draft: { ...s.draft, [field]: next }, dirty, status: "pending", error: null });
    this.schedule();
  }

  /** Several fields at once (one autosave). */
  updateMany(patch: Partial<ClipDraft>): void {
    const s = this.state;
    const dirty = new Set(s.dirty);
    const draft = { ...s.draft };
    let changed = false;
    for (const [k, v] of Object.entries(patch) as Array<[DraftField, unknown]>) {
      if (sameJson(draft[k], v)) continue;
      (draft as Record<DraftField, unknown>)[k] = v;
      dirty.add(k);
      changed = true;
    }
    if (!changed) return;
    this.commit({ ...s, draft, dirty, status: "pending", error: null });
    this.schedule();
  }

  /** Change the draft for display only (not saved; the next server value replaces it). */
  setLocal<K extends DraftField>(field: K, value: ClipDraft[K]): void {
    const s = this.state;
    if (s.dirty.has(field) || sameJson(s.draft[field], value)) return;
    this.commit({ ...s, draft: { ...s.draft, [field]: value } });
  }

  /** Pause autosave (e.g. while dragging); returns the release function. */
  suspend(): () => void {
    this.suspended++;
    this.clearTimer();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.suspended = Math.max(0, this.suspended - 1);
      this.schedule();
    };
  }

  // ------------------------------------------------------------------ server data
  /** Server snapshot (query cache / WebSocket). Older snapshots are ignored. */
  receiveServer(clip: ClipRead): void {
    const s = this.state;
    if (clip === s.base || clip.id !== s.base.id) return;
    if (Date.parse(clip.updated_at) < Date.parse(s.base.updated_at)) return;
    const draft = { ...s.draft };
    let changed = false;
    for (const f of DRAFT_FIELDS) {
      if (s.dirty.has(f) || s.inflight.has(f)) continue;
      if (!sameJson(draft[f], clip[f])) {
        (draft as Record<DraftField, unknown>)[f] = clip[f];
        changed = true;
      }
    }
    this.commit({ ...s, base: clip, draft: changed ? draft : s.draft });
  }

  /** Take these fields from the server even if edited locally (after "Regenerate subtitles"). */
  acceptServer(clip: ClipRead, fields: readonly DraftField[]): void {
    const s = this.state;
    const dirty = new Set(s.dirty);
    const draft = { ...s.draft };
    for (const f of fields) {
      dirty.delete(f);
      (draft as Record<DraftField, unknown>)[f] = clip[f];
    }
    const newer = Date.parse(clip.updated_at) >= Date.parse(s.base.updated_at);
    this.commit({
      ...s,
      base: newer ? clip : s.base,
      draft,
      dirty,
      status: dirty.size ? s.status : s.inflight.size ? "saving" : "saved",
    });
  }

  // ------------------------------------------------------------------ saving
  private clearTimer(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private schedule(): void {
    this.clearTimer();
    if (this.suspended > 0 || this.state.dirty.size === 0) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.save();
    }, this.deps.debounceMs ?? 700);
  }

  private async save(): Promise<boolean> {
    while (this.inflightPromise) await this.inflightPromise;
    const s = this.state;
    if (s.dirty.size === 0) return s.status !== "error";
    const fields = [...s.dirty];
    const invalid = validateDraft(s.draft, fields, this.deps.sourceDuration);
    if (invalid) {
      this.commit({
        ...s,
        status: "error",
        error: new ApiError({ code: "validation_error", message: invalid, recoverable: true, details: {} }, 0),
      });
      return false;
    }
    const patch = Object.fromEntries(fields.map((f) => [f, s.draft[f]])) as ClipUpdate;
    this.commit({ ...s, dirty: new Set(), inflight: new Set(fields), status: "saving", error: null });
    const promise = this.deps.save(s.base.id, patch).then(
      (clip) => {
        this.deps.onSaved(clip);
        const cur = this.state;
        const draft = { ...cur.draft };
        for (const f of DRAFT_FIELDS) {
          if (!cur.dirty.has(f)) (draft as Record<DraftField, unknown>)[f] = clip[f];
        }
        this.commit({
          ...cur,
          draft,
          base: clip,
          inflight: new Set(),
          status: cur.dirty.size ? "pending" : "saved",
          error: null,
          savedAt: Date.now(),
        });
        return true;
      },
      (err: unknown) => {
        const cur = this.state;
        const dirty = new Set(cur.dirty);
        for (const f of fields) dirty.add(f);
        const error =
          err instanceof ApiError
            ? err
            : new ApiError({ code: "internal_error", message: String(err), recoverable: true, details: {} }, 0);
        this.commit({ ...cur, dirty, inflight: new Set(), status: "error", error });
        return false;
      },
    );
    this.inflightPromise = promise;
    try {
      return await promise;
    } finally {
      this.inflightPromise = null;
      if (this.state.status === "pending") this.schedule();
    }
  }

  /** Save now; resolves true when everything is persisted. */
  async flush(): Promise<boolean> {
    this.clearTimer();
    if (this.inflightPromise) await this.inflightPromise;
    if (this.state.dirty.size === 0) return this.state.status !== "error";
    return this.save();
  }

  /** Drop unsaved edits (back to the last server snapshot). */
  discard(): void {
    this.clearTimer();
    const s = this.state;
    this.commit({ ...s, draft: pickDraft(s.base), dirty: new Set(), status: s.inflight.size ? "saving" : "idle", error: null });
  }

  retry(): void {
    void this.flush();
  }

  /** Persist pending edits when the editor unmounts (fire and forget). */
  flushOnLeave(): void {
    if (this.state.dirty.size > 0) void this.flush();
  }
}
