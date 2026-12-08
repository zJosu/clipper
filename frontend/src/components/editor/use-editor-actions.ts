"use client";

import { useMemo } from "react";

import type {
  ClipSegment,
  CropKeyframe,
  ExportSettings,
  OverlayStyle,
  ReframeMethod,
  ReframePlan,
  SubtitleStyle,
  SubtitleTrack,
  TextOverlay,
  Transition,
  ZoomEvent,
} from "@/lib/api/types";
import { DEFAULT_SPLIT_BOTTOM, DEFAULT_SPLIT_TOP, effectiveKeyframes, interpolateCenter } from "@/lib/geometry";
import { remapComposition, totalDuration, type CompositionTracks } from "@/lib/timeline";

import {
  deleteSegment as deleteSegmentOp,
  insertSegment,
  mergeAiZooms,
  moveSegment as moveSegmentOp,
  newOverlayAt,
  newZoomAt,
  removeSilences as removeSilencesOp,
  segmentAt,
  setTransition as setTransitionOp,
  splitSegments,
  transcriptWords,
  trimSegment,
  type TimedWord,
} from "./composition";
import type { ClipDraft, DraftField } from "./draft-store";
import { useEditor } from "./editor-context";
import { sortCues, upsertKeyframe } from "./editor-utils";
import { overlayPreset } from "./overlay-presets";

/** Composition captured when a gesture starts: every move recomputes the tracks from it (no drift). */
export interface CompositionSnapshot extends CompositionTracks {
  segments: ClipSegment[];
}

const r3 = (v: number): number => Math.round(v * 1000) / 1000;

/** Higher-level edit operations on the draft (all persisted through autosave, all undoable). */
export function useEditorActions() {
  const { store, controller, ui, source, transcript } = useEditor();

  return useMemo(() => {
    const draft = (): ClipDraft => store.getState().draft;
    const total = () => totalDuration(draft().segments);

    const snapshot = (): CompositionSnapshot => {
      const d = draft();
      return { segments: d.segments, reframe: d.reframe, subtitle_track: d.subtitle_track, overlays: d.overlays, zooms: d.zooms };
    };

    /**
     * New segments: every output-time track is remapped through source time (lib/timeline, §16.2). Tracks with
     * pending edits are saved together with the segments (already remapped); the others are only remapped locally
     * — the server remaps them the same way (and rebuilds generated subtitles) when it receives the segments.
     */
    const applySegments = (segments: ClipSegment[], snap: CompositionSnapshot = snapshot()) => {
      const remapped = remapComposition(snap, snap.segments, segments);
      const dirty = store.getState().dirty;
      const patch: Partial<ClipDraft> = { segments };
      const local: Partial<ClipDraft> = {};
      const route = <K extends "reframe" | "subtitle_track" | "overlays" | "zooms">(field: K, value: ClipDraft[K]) => {
        if (dirty.has(field as DraftField)) patch[field] = value;
        else local[field] = value;
      };
      route("reframe", remapped.reframe);
      route("subtitle_track", remapped.subtitle_track);
      route("overlays", remapped.overlays);
      route("zooms", remapped.zooms);
      store.updateMany(patch, { local, coalesce: "segments" });
    };

    // ---------------------------------------------------------------- cuts
    const splitAtPlayhead = (): boolean => {
      const next = splitSegments(draft().segments, controller.time);
      if (!next) return false;
      store.breakCoalescing();
      applySegments(next);
      return true;
    };

    const deleteSegment = (id: string): boolean => {
      const segs = draft().segments;
      const idx = segs.findIndex((s) => s.id === id);
      const next = deleteSegmentOp(segs, idx);
      if (!next) return false;
      store.breakCoalescing();
      applySegments(next);
      if (ui.selection?.kind === "segment" && ui.selection.id === id) ui.setSelection(null);
      controller.seek(Math.min(controller.time, totalDuration(next)));
      return true;
    };

    const moveSegment = (from: number, to: number) => {
      const next = moveSegmentOp(draft().segments, from, to);
      if (!next) return;
      store.breakCoalescing();
      applySegments(next);
    };

    const trimSegmentEdge = (index: number, edge: "start" | "end", value: number, snap: CompositionSnapshot) => {
      applySegments(trimSegment(snap.segments, index, edge, value, source.duration), snap);
    };

    /** I / O: cut the segment under the playhead before (start) / after (end) the playhead. */
    const trimAtPlayhead = (edge: "start" | "end"): boolean => {
      const segs = draft().segments;
      const i = segmentAt(segs, controller.time);
      const seg = segs[i];
      if (!seg) return false;
      const src = controller.sourceTime();
      if (edge === "start" ? seg.end - src < 0.2 : src - seg.start < 0.2) return false;
      store.breakCoalescing();
      applySegments(trimSegment(segs, i, edge, src, source.duration));
      if (edge === "start") controller.seek(totalDuration(segs.slice(0, i)));
      return true;
    };

    const insertFragment = (range: { start: number; end: number }, afterId: string | null): boolean => {
      const segs = draft().segments;
      const after = afterId === null ? null : segs.findIndex((s) => s.id === afterId);
      const res = insertSegment(segs, range, after === -1 ? null : after, source.duration);
      if (!res) return false;
      store.breakCoalescing();
      applySegments(res.segments);
      ui.setSelection({ kind: "segment", id: res.segments[res.index].id });
      controller.seek(totalDuration(res.segments.slice(0, res.index)));
      return true;
    };

    const setTransition = (index: number, transition: Transition) => {
      const segs = draft().segments;
      if (!segs[index]) return;
      store.update("segments", setTransitionOp(segs, index, transition), { coalesce: `transition:${segs[index].id}` });
    };

    /** Cut pauses ≥ 0.6 s between transcript words (see composition.removeSilences). */
    const removeSilences = (words: readonly TimedWord[] = transcriptWords(transcript)): number => {
      const segs = draft().segments;
      const next = removeSilencesOp(segs, words);
      if (!next) return 0;
      store.breakCoalescing();
      applySegments(next);
      return totalDuration(segs) - totalDuration(next);
    };

    // ---------------------------------------------------------------- overlays
    const setOverlays = (fn: (o: TextOverlay[]) => TextOverlay[], coalesce?: string) =>
      store.update("overlays", (o) => [...fn(o)].sort((a, b) => a.start - b.start), { coalesce });

    const addOverlay = (
      kind: TextOverlay["kind"],
      opts: { text?: string; style?: OverlayStyle; origin?: TextOverlay["origin"] } = {},
    ): TextOverlay | null => {
      const { text, style } = opts;
      const d = draft();
      const preset = kind === "hook" ? "hook_bold" : kind === "cta" ? "hook_box" : "label";
      const o = newOverlayAt(
        d.overlays,
        kind,
        text ?? (kind === "hook" ? "Your hook here" : kind === "cta" ? "Follow for more" : "Text"),
        kind === "hook" ? 0 : controller.time,
        total(),
        style ?? overlayPreset(preset),
        kind === "hook" ? 3 : 2.5,
      );
      if (!o) return null;
      if (opts.origin) o.origin = opts.origin;
      store.breakCoalescing();
      setOverlays((list) => [...list, o]);
      ui.setSelection({ kind: "overlay", id: o.id });
      return o;
    };

    const updateOverlay = (id: string, patch: Partial<TextOverlay>, coalesce?: string) =>
      setOverlays((list) => list.map((o) => (o.id === id ? { ...o, ...patch, origin: patch.origin ?? o.origin } : o)), coalesce ?? `overlay:${id}`);

    const patchOverlayStyle = (id: string, patch: Partial<OverlayStyle>) =>
      setOverlays((list) => list.map((o) => (o.id === id ? { ...o, style: { ...o.style, ...patch } } : o)), `overlay-style:${id}`);

    const removeOverlay = (id: string) => {
      store.breakCoalescing();
      setOverlays((list) => list.filter((o) => o.id !== id));
      if (ui.selection?.kind === "overlay" && ui.selection.id === id) ui.setSelection(null);
    };

    // ---------------------------------------------------------------- zooms
    const setZooms = (fn: (z: ZoomEvent[]) => ZoomEvent[], coalesce?: string) =>
      store.update("zooms", (z) => [...fn(z)].sort((a, b) => a.start - b.start), { coalesce });

    const addZoomAtPlayhead = (): ZoomEvent | null => {
      const z = newZoomAt(draft().zooms, controller.time, total());
      if (!z) return null;
      store.breakCoalescing();
      setZooms((list) => [...list, z]);
      ui.setSelection({ kind: "zoom", id: z.id });
      return z;
    };

    const updateZoom = (id: string, patch: Partial<ZoomEvent>, coalesce?: string) =>
      setZooms((list) => list.map((z) => (z.id === id ? { ...z, ...patch } : z)), coalesce ?? `zoom:${id}`);

    const removeZoom = (id: string) => {
      store.breakCoalescing();
      setZooms((list) => list.filter((z) => z.id !== id));
      if (ui.selection?.kind === "zoom" && ui.selection.id === id) ui.setSelection(null);
    };

    /** Add reviewed AI zooms; returns how many were added (suggestions overlapping a user zoom are skipped). */
    const acceptZooms = (accepted: readonly ZoomEvent[]): number => {
      if (accepted.length === 0) return 0;
      const { zooms, added } = mergeAiZooms(draft().zooms, accepted);
      store.breakCoalescing();
      store.update("zooms", zooms);
      return added;
    };

    /** Delete / Backspace: removes the selected segment, text or zoom. */
    const deleteSelection = (): boolean => {
      const sel = ui.selection;
      if (!sel) return false;
      if (sel.kind === "segment") return deleteSegment(sel.id);
      if (sel.kind === "overlay") removeOverlay(sel.id);
      else removeZoom(sel.id);
      return true;
    };

    // ---------------------------------------------------------------- style / export / subtitles
    const patchReframe = (patch: Partial<ReframePlan>) => store.update("reframe", (p) => ({ ...p, ...patch }));
    const patchStyle = (patch: Partial<SubtitleStyle>) => store.update("subtitle_style", (s) => ({ ...s, ...patch }));
    const patchExport = (patch: Partial<ExportSettings>) => store.update("export_settings", (s) => ({ ...s, ...patch }));

    /** Replace the subtitle track (manual edit → `edited: true`, cues kept sorted). */
    const setTrack = (fn: (t: SubtitleTrack) => SubtitleTrack) =>
      store.update("subtitle_track", (t) => {
        const base: SubtitleTrack = t ?? { language: null, translated_from: null, edited: true, cues: [] };
        const next = fn(base);
        return { ...next, edited: true, cues: sortCues(next.cues) };
      });

    // ---------------------------------------------------------------- framing (keyframes in output time)
    const centerAt = (plan: ReframePlan, t: number) => interpolateCenter(effectiveKeyframes(plan), t);

    const setMethod = (next: ReframeMethod) => {
      const plan = draft().reframe;
      if (plan.method === next) return;
      ui.rememberReframe(plan.method, {
        keyframes: plan.keyframes,
        split_top: plan.split_top,
        split_bottom: plan.split_bottom,
        source: plan.source,
      });
      const mem = ui.reframeMemory[next];
      const t = Math.max(0, controller.time);
      let keyframes: CropKeyframe[] = plan.keyframes;
      let source = plan.source;
      if (next === "smart") {
        keyframes = mem?.keyframes ?? (plan.method === "fit" || plan.method === "split" ? plan.keyframes : []);
        source = mem?.source ?? plan.source;
      } else if (next === "manual") {
        if (mem?.keyframes && mem.keyframes.length > 0) keyframes = mem.keyframes;
        else {
          const c = centerAt(plan.method === "fit" || plan.method === "split" ? { ...plan, method: "smart" } : plan, t);
          keyframes = [{ t: 0, x: Math.round(c.cx * 10000) / 10000, y: Math.round(c.cy * 10000) / 10000 }];
        }
      } else if (next === "center") {
        keyframes = [{ t: 0, x: 0.5, y: 0.5 }];
      }
      const patch: ReframePlan = { ...plan, method: next, keyframes, source };
      if (next === "split") {
        patch.split_top = mem?.split_top ?? plan.split_top ?? DEFAULT_SPLIT_TOP;
        patch.split_bottom = mem?.split_bottom ?? plan.split_bottom ?? DEFAULT_SPLIT_BOTTOM;
      }
      store.update("reframe", patch);
    };

    /** Manual framing: set the crop center at the playhead (switches Smart/Center to Manual). */
    const setCenterAtPlayhead = (cx: number, cy: number) => {
      const d = draft();
      const t = Math.max(0, controller.time);
      let plan = d.reframe;
      if (plan.method !== "manual") {
        ui.rememberReframe(plan.method, { keyframes: plan.keyframes, source: plan.source });
        plan = { ...plan, method: "manual", keyframes: [] };
      }
      // one keyframe = static framing (moved as a whole); with a path, edit / insert the keyframe at the playhead
      const keyframes = plan.keyframes.length <= 1 ? upsertKeyframe([], 0, cx, cy) : upsertKeyframe(plan.keyframes, t, cx, cy);
      store.update("reframe", { ...plan, keyframes });
    };

    const addKeyframeAtPlayhead = () => {
      const d = draft();
      const t = Math.max(0, controller.time);
      const c = centerAt(d.reframe, t);
      const base = d.reframe.method === "manual" ? d.reframe.keyframes : [];
      store.update("reframe", { ...d.reframe, method: "manual", keyframes: upsertKeyframe(base, t, c.cx, c.cy) });
      ui.setSelectedKeyframe(r3(t));
    };

    const deleteKeyframe = (t: number) => {
      const plan = draft().reframe;
      if (plan.method !== "manual") return;
      const kfs = plan.keyframes.filter((k) => Math.abs(k.t - t) > 1e-6);
      if (kfs.length === 0) return; // keep at least one keyframe
      store.update("reframe", { ...plan, keyframes: kfs });
      ui.setSelectedKeyframe(null);
    };

    return {
      snapshot,
      applySegments,
      splitAtPlayhead,
      deleteSegment,
      moveSegment,
      trimSegmentEdge,
      trimAtPlayhead,
      insertFragment,
      setTransition,
      removeSilences,
      setOverlays,
      addOverlay,
      updateOverlay,
      patchOverlayStyle,
      removeOverlay,
      setZooms,
      addZoomAtPlayhead,
      updateZoom,
      removeZoom,
      acceptZooms,
      deleteSelection,
      patchReframe,
      patchStyle,
      patchExport,
      setTrack,
      setMethod,
      setCenterAtPlayhead,
      addKeyframeAtPlayhead,
      deleteKeyframe,
    };
  }, [store, controller, ui, source.duration, transcript]);
}

export type EditorActions = ReturnType<typeof useEditorActions>;
