import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/client";
import { DEFAULT_EXPORT_SETTINGS, DEFAULT_SUBTITLE_STYLE } from "@/lib/api/constants";
import type { ClipRead, ClipUpdate } from "@/lib/api/types";

import { COALESCE_MS, ClipDraftStore, validateDraft } from "../draft-store";

function makeClip(over: Partial<ClipRead> = {}): ClipRead {
  return {
    id: "c1",
    project_id: "p1",
    project_title: "P",
    rank: 1,
    origin: "ai",
    status: "proposed",
    start: 10,
    end: 30,
    duration: 20,
    segments: [{ id: "s1", start: 10, end: 30, transition_in: { type: "none", duration: 0.3 } }],
    overlays: [],
    zooms: [],
    publish: null,
    template_id: null,
    filler: null,
    motion: null,
    title: "Title",
    description: "",
    rationale: "",
    category: "news",
    scores: { interest: 50, retention: 50, visual_quality: 50, hook: 50, overall: 50, instruction_match: null },
    transcript_excerpt: "",
    hashtags: [],
    reframe: {
      method: "smart",
      keyframes: [],
      zoom: 1,
      background_blur: 40,
      split_top: null,
      split_bottom: null,
      split_ratio: 0.5,
      source: null,
    },
    subtitles_enabled: true,
    subtitle_style: DEFAULT_SUBTITLE_STYLE,
    subtitle_track: null,
    volume: 1,
    export_settings: DEFAULT_EXPORT_SETTINGS,
    reviewed: false,
    creator_notes: "",
    attribution_text: "",
    preview_url: null,
    preview_stale: true,
    thumbnail_url: null,
    export_url: null,
    exported_at: null,
    created_at: "2026-12-06T10:00:00Z",
    updated_at: "2026-12-06T10:00:00Z",
    ...over,
  };
}

describe("ClipDraftStore", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("debounces and sends only the changed fields", async () => {
    const save = vi.fn(async (_id: string, patch: ClipUpdate) =>
      makeClip({ ...(patch as Partial<ClipRead>), updated_at: "2026-12-06T10:00:05Z" }),
    );
    const store = new ClipDraftStore(makeClip(), { save, onSaved: () => undefined, sourceDuration: 60, debounceMs: 500 });
    store.update("title", "A");
    store.update("title", "AB");
    store.update("volume", 1.5);
    expect(store.getState().status).toBe("pending");
    await vi.advanceTimersByTimeAsync(499);
    expect(save).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(10);
    expect(save).toHaveBeenCalledTimes(1);
    expect(save.mock.calls[0][1]).toEqual({ title: "AB", volume: 1.5 });
    expect(store.getState().status).toBe("saved");
    expect(store.isDirty).toBe(false);
  });

  it("keeps local edits over server snapshots and ignores stale ones", () => {
    const store = new ClipDraftStore(makeClip(), { save: vi.fn(), onSaved: () => undefined, sourceDuration: 60 });
    store.update("title", "Local");
    store.receiveServer(makeClip({ title: "Server", description: "new", updated_at: "2026-12-06T10:01:00Z" }));
    expect(store.getState().draft.title).toBe("Local");
    expect(store.getState().draft.description).toBe("new");
    store.receiveServer(makeClip({ description: "old", updated_at: "2026-12-06T09:00:00Z" }));
    expect(store.getState().draft.description).toBe("new");
  });

  it("validates before saving and keeps the fields dirty on failure", async () => {
    const save = vi.fn(async () => {
      throw new ApiError({ code: "validation_error", message: "nope", recoverable: true, details: {} }, 422);
    });
    const store = new ClipDraftStore(makeClip(), { save, onSaved: () => undefined, sourceDuration: 60 });
    store.updateMany({ start: 29.5 });
    expect(await store.flush()).toBe(false);
    expect(save).not.toHaveBeenCalled();
    expect(store.getState().error?.message).toMatch(/at least/);
    store.updateMany({ start: 12 });
    expect(await store.flush()).toBe(false);
    expect(save).toHaveBeenCalledTimes(1);
    expect(store.getState().dirty.has("start")).toBe(true);
    store.discard();
    expect(store.getState().draft.start).toBe(10);
    expect(store.isDirty).toBe(false);
  });

  it("suspends autosave during gestures", async () => {
    const save = vi.fn(async () => makeClip({ updated_at: "2026-12-06T10:00:05Z" }));
    const store = new ClipDraftStore(makeClip(), { save, onSaved: () => undefined, sourceDuration: 60, debounceMs: 100 });
    const release = store.suspend();
    store.update("title", "drag");
    await vi.advanceTimersByTimeAsync(500);
    expect(save).not.toHaveBeenCalled();
    release();
    await vi.advanceTimersByTimeAsync(150);
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("validateDraft checks ranges and cues", () => {
    const d = makeClip();
    expect(validateDraft({ ...d, end: 80 }, ["end"], 60)).toMatch(/after the end/);
    expect(
      validateDraft(
        { ...d, subtitle_track: { language: null, translated_from: null, edited: true, cues: [{ id: 1, start: 2, end: 1, text: "x", words: [] }] } },
        ["subtitle_track"],
        60,
      ),
    ).toMatch(/Caption 1/);
    expect(validateDraft(d, ["title"], 60)).toBeNull();
  });

  it("undo/redo over the whole draft; quick typing coalesces into one step", async () => {
    const save = vi.fn(async (_id: string, patch: ClipUpdate) => makeClip({ ...(patch as Partial<ClipRead>), updated_at: "2026-12-06T10:00:05Z" }));
    const store = new ClipDraftStore(makeClip(), { save, onSaved: () => undefined, sourceDuration: 60, debounceMs: 100 });
    expect(store.canUndo).toBe(false);
    store.update("title", "A");
    store.update("title", "AB"); // same field within COALESCE_MS → same step
    vi.advanceTimersByTime(COALESCE_MS + 10);
    store.update("volume", 1.5);
    expect(store.getState().canUndo).toBe(true);
    expect(store.undo()).toBe(true);
    expect(store.getState().draft.volume).toBe(1);
    expect(store.getState().draft.title).toBe("AB");
    expect(store.undo()).toBe(true);
    expect(store.getState().draft.title).toBe("Title");
    expect(store.undo()).toBe(false);
    expect(store.redo()).toBe(true);
    expect(store.getState().draft.title).toBe("AB");
    expect(store.getState().canRedo).toBe(true);
    // a new edit clears the redo stack
    store.update("description", "d");
    expect(store.canRedo).toBe(false);
  });

  it("history survives autosave and undo saves the restored value", async () => {
    const save = vi.fn(async (_id: string, patch: ClipUpdate) => makeClip({ ...(patch as Partial<ClipRead>), updated_at: "2026-12-06T10:00:05Z" }));
    const store = new ClipDraftStore(makeClip(), { save, onSaved: () => undefined, sourceDuration: 60, debounceMs: 100 });
    store.update("title", "Saved");
    await vi.advanceTimersByTimeAsync(150);
    expect(save).toHaveBeenCalledTimes(1);
    expect(store.canUndo).toBe(true);
    store.undo();
    await vi.advanceTimersByTimeAsync(150);
    expect(save).toHaveBeenCalledTimes(2);
    expect(save.mock.calls[1][1]).toEqual({ title: "Title" });
  });

  it("a gesture is one undo step", () => {
    const store = new ClipDraftStore(makeClip(), { save: vi.fn(), onSaved: () => undefined, sourceDuration: 60 });
    const release = store.suspend();
    store.update("zooms", [{ id: "z1", start: 1, end: 2, scale: 1.2, x: 0.5, y: 0.5, ease: 0.2, origin: "user" }]);
    store.update("zooms", (z) => z.map((e) => ({ ...e, start: 1.5, end: 2.5 })));
    store.update("volume", 0.5);
    expect(store.canUndo).toBe(false);
    release();
    expect(store.canUndo).toBe(true);
    store.undo();
    expect(store.getState().draft.zooms).toEqual([]);
    expect(store.getState().draft.volume).toBe(1);
    expect(store.canUndo).toBe(false);
    // an empty gesture records nothing
    store.suspend()();
    expect(store.canUndo).toBe(false);
  });

  it("history: false and breakCoalescing", () => {
    const store = new ClipDraftStore(makeClip(), { save: vi.fn(), onSaved: () => undefined, sourceDuration: 60 });
    store.update("title", "x", { history: false });
    expect(store.canUndo).toBe(false);
    store.update("title", "y");
    store.breakCoalescing();
    store.update("title", "z");
    store.undo();
    expect(store.getState().draft.title).toBe("y");
  });

  it("acceptServer with history is undoable", () => {
    const store = new ClipDraftStore(makeClip(), { save: vi.fn(), onSaved: () => undefined, sourceDuration: 60 });
    store.acceptServer(makeClip({ volume: 2, template_id: "t1", updated_at: "2026-12-06T10:01:00Z" }), ["volume", "template_id"], { history: true });
    expect(store.getState().draft.volume).toBe(2);
    store.undo();
    expect(store.getState().draft.volume).toBe(1);
    expect(store.getState().draft.template_id).toBeNull();
    expect(store.getState().dirty.has("volume")).toBe(true);
  });

  it("validateDraft checks segments, overlays and zooms", () => {
    const d = makeClip();
    expect(validateDraft({ ...d, segments: [] }, ["segments"], 60)).not.toBeNull();
    expect(validateDraft({ ...d, segments: [{ id: "a", start: 5, end: 5.1, transition_in: { type: "none", duration: 0.3 } }] }, ["segments"], 60)).not.toBeNull();
    expect(validateDraft({ ...d, segments: [{ id: "a", start: 50, end: 70, transition_in: { type: "none", duration: 0.3 } }] }, ["segments"], 60)).not.toBeNull();
    expect(validateDraft(d, ["segments", "overlays", "zooms"], 60)).toBeNull();
  });
});
