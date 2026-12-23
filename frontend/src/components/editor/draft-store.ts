/**
 * Local draft of a clip with debounced autosave (PATCH /api/clips/{id} with only the changed fields).
 *
 * - `update` marks a field dirty; after `debounceMs` without edits the dirty fields are sent.
 * - Fields being saved ("inflight") and dirty fields are never overwritten by server data (WebSocket updates or
 *   the PATCH response); every other field follows the server (e.g. subtitles rebuilt after a trim).
 * - `setLocal` changes the draft for display without saving (server-derived values recomputed locally).
 * - `flush()` saves immediately and resolves when everything is persisted (or false on error).
 * - Undo/redo over the whole draft (`undo`, `redo`): every edit records the previous draft; edits made while a
 *   gesture is open (`suspend()` — drags) collapse into one step, and quick successive edits of the same fields
 *   (typing) are coalesced. History is independent from saving: autosave and server snapshots keep it.
 * - External store (subscribe/getState) for useSyncExternalStore.
 */
import { ApiError } from "@/lib/api/client";
import type { ClipRead, ClipUpdate } from "@/lib/api/types";

import { totalDuration } from "@/lib/timeline";

import { MIN_CLIP_S } from "./editor-utils";

/** Undo steps kept in memory. */
export const HISTORY_LIMIT = 200;
/** Successive edits of the same fields within this window (ms) form a single undo step (typing). */
export const COALESCE_MS = 800;
/** Minimum segment length (ClipSegment validator). */
export const MIN_SEGMENT_S = 0.2;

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
  // v2 composition
  "segments",
  "overlays",
  "zooms",
  "publish",
  "template_id",
  "filler",
  "motion",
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
  /** undo / redo availability (stack sizes) */
  canUndo: boolean;
  canRedo: boolean;
}

/** Options of an edit: `history: false` skips the undo stack; `coalesce` overrides the coalescing key. */
export interface EditOptions {
  history?: boolean;
  coalesce?: string;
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
  if (has("segments")) {
    if (d.segments.length === 0) return "A clip needs at least one segment";
    if (d.segments.length > 60) return "A clip can have at most 60 segments";
    for (const [i, seg] of d.segments.entries()) {
      if (!(seg.start >= 0)) return `Segment ${i + 1} starts before 0:00`;
      if (seg.end - seg.start < MIN_SEGMENT_S - 1e-9) return `Segment ${i + 1} must last at least ${MIN_SEGMENT_S}s`;
      if (sourceDuration !== null && seg.end > sourceDuration + 0.05) return `Segment ${i + 1} ends after the end of the video`;
    }
    if (totalDuration(d.segments) < MIN_CLIP_S) return `Clips must last at least ${MIN_CLIP_S}s`;
  }
  if (has("overlays")) {
    if (d.overlays.length > 40) return "A clip can have at most 40 texts";
    for (const o of d.overlays) {
      if (!o.text.trim()) return "Texts can't be empty";
      if (o.text.length > 300) return "Texts are limited to 300 characters";
      if (!(o.end > o.start) || o.start < 0) return `The text “${o.text.slice(0, 24)}” has invalid timing`;
    }
  }
  if (has("zooms")) {
    if (d.zooms.length > 60) return "A clip can have at most 60 zooms";
    for (const z of d.zooms) {
      if (!(z.end > z.start) || z.start < 0) return "A zoom has invalid timing";
      if (!(z.scale >= 1 && z.scale <= 2.5)) return "Zoom scale must be between 1× and 2.5×";
    }
  }
  if (has("creator_notes") && d.creator_notes.length > 10000) return "Creator notes are limited to 10,000 characters";
  if (has("attribution_text") && d.attribution_text.length > 4000) return "Attribution is limited to 4,000 characters";
  return null;
}

type Listener = () => void;

/**
 * Fields restored by undo/redo without being saved: they are derived by the server (start/end follow the
 * segments). A subtitle track that was not edited by hand is also only restored locally — the server rebuilds it.
 */
/** Fields saved outside the draft (publish texts are saved by their dialog): undo never reverts them. */
const NOT_UNDOABLE: ReadonlySet<DraftField> = new Set<DraftField>(["publish"]);

function restoreLocally(field: DraftField, value: unknown): boolean {
  if (field === "start" || field === "end") return true;
  if (field === "subtitle_track") return !value || !(value as { edited: boolean }).edited;
  return false;
}

export class ClipDraftStore {
  private state: DraftState;
  private past: ClipDraft[] = [];
  private future: ClipDraft[] = [];
  /** coalescing of successive edits: key of the last recorded step and when it was last extended */
  private lastKey: string | null = null;
  private lastAt = 0;
  /** draft at the start of the outermost open gesture */
  private gestureStart: ClipDraft | null = null;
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
      canUndo: false,
      canRedo: false,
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
    const canUndo = this.past.length > 0;
    const canRedo = this.future.length > 0;
    this.state = next.canUndo === canUndo && next.canRedo === canRedo ? next : { ...next, canUndo, canRedo };
    for (const fn of this.listeners) fn();
  }

  // ------------------------------------------------------------------ history
  /** Record `before` as an undo step for an edit of `fields` (coalesced inside gestures / quick typing). */
  private record(before: ClipDraft, fields: readonly string[], opts: EditOptions | undefined): void {
    if (opts?.history === false) return;
    if (this.gestureStart) return; // the whole gesture becomes one step when it ends
    const key = opts?.coalesce ?? [...fields].sort().join(",");
    const now = Date.now();
    if (key === this.lastKey && now - this.lastAt < COALESCE_MS && this.past.length > 0) {
      this.lastAt = now;
      this.future = [];
      return;
    }
    this.pushPast(before);
    this.lastKey = key;
    this.lastAt = now;
  }

  private pushPast(before: ClipDraft): void {
    this.past.push(before);
    if (this.past.length > HISTORY_LIMIT) this.past.shift();
    this.future = [];
  }

  /** Close the coalescing window: the next edit always starts a new undo step. */
  breakCoalescing(): void {
    this.lastKey = null;
  }

  get canUndo(): boolean {
    return this.past.length > 0;
  }

  get canRedo(): boolean {
    return this.future.length > 0;
  }

  /** Back to the draft before the last edit (saved through autosave like any edit). */
  undo(): boolean {
    const prev = this.past.pop();
    if (!prev) return false;
    this.future.push(this.state.draft);
    this.lastKey = null;
    this.applySnapshot(prev);
    return true;
  }

  redo(): boolean {
    const next = this.future.pop();
    if (!next) return false;
    this.past.push(this.state.draft);
    this.lastKey = null;
    this.applySnapshot(next);
    return true;
  }

  private applySnapshot(target: ClipDraft): void {
    const s = this.state;
    const dirty = new Set(s.dirty);
    const draft = { ...s.draft };
    let saved = false;
    for (const f of DRAFT_FIELDS) {
      if (NOT_UNDOABLE.has(f) || sameJson(draft[f], target[f])) continue;
      (draft as Record<DraftField, unknown>)[f] = target[f];
      if (!restoreLocally(f, target[f])) {
        dirty.add(f);
        saved = true;
      }
    }
    this.commit({ ...s, draft, dirty, status: saved || dirty.size ? "pending" : s.status, error: null });
    this.schedule();
  }

  // ------------------------------------------------------------------ edits
  update<K extends DraftField>(
    field: K,
    value: ClipDraft[K] | ((prev: ClipDraft[K]) => ClipDraft[K]),
    opts?: EditOptions,
  ): void {
    const s = this.state;
    const prev = s.draft[field];
    const next = typeof value === "function" ? (value as (p: ClipDraft[K]) => ClipDraft[K])(prev) : value;
    if (sameJson(prev, next)) return;
    this.record(s.draft, [field], opts);
    const dirty = new Set(s.dirty);
    dirty.add(field);
    this.commit({ ...s, draft: { ...s.draft, [field]: next }, dirty, status: "pending", error: null });
    this.schedule();
  }

  /**
   * Several fields at once (one autosave, one undo step). Fields in `local` change the draft for display only
   * (like `setLocal`) — e.g. a server-derived track remapped locally until the server answers.
   */
  updateMany(patch: Partial<ClipDraft>, opts?: EditOptions & { local?: Partial<ClipDraft> }): void {
    const s = this.state;
    const dirty = new Set(s.dirty);
    const draft = { ...s.draft };
    const changedFields: DraftField[] = [];
    for (const [k, v] of Object.entries(patch) as Array<[DraftField, unknown]>) {
      if (sameJson(draft[k], v)) continue;
      (draft as Record<DraftField, unknown>)[k] = v;
      dirty.add(k);
      changedFields.push(k);
    }
    let localChanged = false;
    for (const [k, v] of Object.entries(opts?.local ?? {}) as Array<[DraftField, unknown]>) {
      if (dirty.has(k) || sameJson(draft[k], v)) continue;
      (draft as Record<DraftField, unknown>)[k] = v;
      localChanged = true;
    }
    if (changedFields.length === 0 && !localChanged) return;
    if (changedFields.length > 0) this.record(s.draft, changedFields, opts);
    this.commit({ ...s, draft, dirty, status: changedFields.length ? "pending" : s.status, error: null });
    if (changedFields.length) this.schedule();
  }

  /** Change the draft for display only (not saved; the next server value replaces it). */
  setLocal<K extends DraftField>(field: K, value: ClipDraft[K]): void {
    const s = this.state;
    if (s.dirty.has(field) || sameJson(s.draft[field], value)) return;
    this.commit({ ...s, draft: { ...s.draft, [field]: value } });
  }

  /**
   * Open a gesture (e.g. a drag): autosave pauses and every edit until the release function is called becomes a
   * single undo step. Returns the release function.
   */
  suspend(): () => void {
    this.suspended++;
    this.clearTimer();
    const outermost = this.gestureStart === null;
    if (outermost) this.gestureStart = this.state.draft;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.suspended = Math.max(0, this.suspended - 1);
      if (outermost && this.gestureStart) {
        const before = this.gestureStart;
        this.gestureStart = null;
        const changed = DRAFT_FIELDS.some((f) => !sameJson(before[f], this.state.draft[f]) && this.state.dirty.has(f));
        if (changed) {
          this.pushPast(before);
          this.lastKey = null;
          this.commit({ ...this.state });
        }
      }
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

  /**
   * Take these fields from the server even if edited locally (after "Regenerate subtitles", applying a template…).
   * With `history: true` the change is an undo step (undo restores — and saves — the previous values).
   */
  acceptServer(clip: ClipRead, fields: readonly DraftField[], opts?: { history?: boolean }): void {
    const s = this.state;
    if (opts?.history && fields.some((f) => !sameJson(s.draft[f], clip[f]))) {
      this.pushPast(s.draft);
      this.lastKey = null;
    }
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
