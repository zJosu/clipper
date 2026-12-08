"use client";

import { useMemo } from "react";

import type {
  CropKeyframe,
  ExportSettings,
  ReframeMethod,
  ReframePlan,
  SubtitleStyle,
  SubtitleTrack,
} from "@/lib/api/types";
import { DEFAULT_SPLIT_BOTTOM, DEFAULT_SPLIT_TOP, interpolateCenter, effectiveKeyframes } from "@/lib/geometry";

import type { ClipDraft } from "./draft-store";
import { useEditor } from "./editor-context";
import { shiftKeyframes, shiftTrack, sortCues, upsertKeyframe } from "./editor-utils";

export interface RangeSnapshot {
  start: number;
  reframe: ReframePlan;
  subtitle_track: SubtitleTrack | null;
}

const r3 = (v: number): number => Math.round(v * 1000) / 1000;

/** Higher-level edit operations on the draft (all persisted through autosave). */
export function useEditorActions() {
  const { store, controller, ui } = useEditor();

  return useMemo(() => {
    const draft = (): ClipDraft => store.getState().draft;

    const snapshotRange = (): RangeSnapshot => {
      const d = draft();
      return { start: d.start, reframe: d.reframe, subtitle_track: d.subtitle_track };
    };

    /**
     * New in/out points. Clip-relative data computed from `snap` (taken when the gesture started) is re-anchored so
     * it stays on the same source frames: manual keyframes and manually edited captions are saved shifted; smart
     * keyframes and generated captions are shifted locally until the server recomputes them.
     */
    const setRange = (start: number, end: number, snap: RangeSnapshot = snapshotRange()) => {
      const s = r3(start);
      const e = r3(end);
      const delta = snap.start - s;
      const patch: Partial<ClipDraft> = { start: s, end: e };
      const plan = snap.reframe;
      const track = snap.subtitle_track;
      // A pending (unsaved) framing edit is sent together with the new times: its clip-relative keyframes must
      // be re-anchored too, otherwise the server stores them against the new start (it only replans when the
      // PATCH carries no framing).
      const reframePending = store.getState().dirty.has("reframe");
      if (Math.abs(delta) > 1e-9) {
        if ((plan.method === "manual" || reframePending) && plan.keyframes.length > 0) {
          patch.reframe = { ...plan, keyframes: shiftKeyframes(plan.keyframes, delta) };
        } else if (reframePending) {
          patch.reframe = plan;
        }
        if (track?.edited) patch.subtitle_track = shiftTrack(track, delta, e - s);
      } else {
        if (plan.method === "manual" || reframePending) patch.reframe = plan;
        if (track?.edited) patch.subtitle_track = track;
      }
      store.updateMany(patch);
      if (Math.abs(delta) > 1e-9) {
        if (plan.method !== "manual" && !reframePending && plan.keyframes.length > 0) {
          store.setLocal("reframe", { ...plan, keyframes: shiftKeyframes(plan.keyframes, delta) });
        }
        if (track && !track.edited) store.setLocal("subtitle_track", shiftTrack(track, delta, e - s));
      }
      controller.setRange(s, e);
    };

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

    /** Crop center currently applied at clip time t (for initializing manual framing). */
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
      const t = Math.max(0, controller.time - draft().start);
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
      const t = Math.max(0, controller.time - d.start);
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
      const t = Math.max(0, controller.time - d.start);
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
      snapshotRange,
      setRange,
      patchReframe,
      patchStyle,
      patchExport,
      setTrack,
      setMethod,
      setCenterAtPlayhead,
      addKeyframeAtPlayhead,
      deleteKeyframe,
    };
  }, [store, controller, ui]);
}

export type EditorActions = ReturnType<typeof useEditorActions>;
