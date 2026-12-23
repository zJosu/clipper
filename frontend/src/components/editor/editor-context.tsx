"use client";

import { createContext, useContext, useSyncExternalStore } from "react";

import type {
  CropKeyframe,
  FontInfo,
  JobRead,
  ProjectRead,
  ReframeMethod,
  SceneList,
  SplitRegion,
  SubtitlePresets,
  Transcript,
  Waveform,
} from "@/lib/api/types";

import type { ClipDraftStore, DraftState } from "./draft-store";
import type { PlayerController } from "./player-controller";

export type InspectorTab = "clip" | "framing" | "subtitles" | "text" | "zoom" | "motion" | "style" | "audio" | "publish" | "export";

/** Element selected on the timeline / preview (Delete removes it). */
export type Selection =
  | { kind: "segment"; id: string }
  | { kind: "overlay"; id: string }
  | { kind: "zoom"; id: string }
  | null;
export type PreviewMode = "live" | "rendered";

export interface SourceInfo {
  url: string;
  width: number;
  height: number;
  duration: number;
  fps: number;
  hasAudio: boolean;
}

/** Per-method framing data remembered while switching methods (until the page is left). */
export interface ReframeMemory {
  keyframes?: CropKeyframe[];
  split_top?: SplitRegion | null;
  split_bottom?: SplitRegion | null;
  source?: string | null;
}

export interface ClipJobs {
  preview: JobRead | undefined;
  exportJob: JobRead | undefined;
  renderPreview: () => Promise<void>;
  startExport: () => Promise<void>;
  rendering: boolean;
  exporting: boolean;
}

export interface EditorUi {
  tab: InspectorTab;
  setTab: (tab: InspectorTab) => void;
  selectedCueId: number | null;
  setSelectedCueId: (id: number | null) => void;
  selectedKeyframe: number | null;
  setSelectedKeyframe: (t: number | null) => void;
  showSafeZones: boolean;
  setShowSafeZones: (v: boolean) => void;
  previewMode: PreviewMode;
  setPreviewMode: (m: PreviewMode) => void;
  reframeMemory: Partial<Record<ReframeMethod, ReframeMemory>>;
  rememberReframe: (method: ReframeMethod, memory: ReframeMemory) => void;
  selection: Selection;
  setSelection: (s: Selection) => void;
  /** overlay whose text is being edited inline (timeline / preview) */
  editingOverlayId: string | null;
  setEditingOverlayId: (id: string | null) => void;
  /** "Add fragment" dialog */
  fragmentOpen: boolean;
  setFragmentOpen: (open: boolean) => void;
}

export interface EditorContextValue {
  store: ClipDraftStore;
  controller: PlayerController;
  project: ProjectRead;
  source: SourceInfo;
  transcript: Transcript | undefined;
  scenes: SceneList | undefined;
  waveform: Waveform | undefined;
  fonts: FontInfo[];
  presets: SubtitlePresets | undefined;
  ui: EditorUi;
  jobs: ClipJobs;
}

export const EditorContext = createContext<EditorContextValue | null>(null);

export function useEditor(): EditorContextValue {
  const ctx = useContext(EditorContext);
  if (!ctx) throw new Error("useEditor must be used inside <EditorContext>");
  return ctx;
}

/** Current draft state (re-renders on every edit / save status change). */
export function useDraftState(): DraftState {
  const { store } = useEditor();
  return useSyncExternalStore(store.subscribe, store.getState, store.getState);
}

export function useDraft() {
  return useDraftState().draft;
}
