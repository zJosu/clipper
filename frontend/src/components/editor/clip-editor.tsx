"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Film } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { EmptyState, ErrorState } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { upsertClip, invalidateProjectClips } from "@/lib/api/cache";
import { api, mediaUrl } from "@/lib/api/client";
import {
  useClip,
  useFonts,
  useProject,
  useScenes,
  useSubtitlePresets,
  useTranscript,
  useWaveform,
} from "@/lib/api/hooks";
import type { ClipRead, ProjectRead, ReframeMethod } from "@/lib/api/types";
import { useOnSoloPlay } from "@/lib/solo-playback";

import { ClipDraftStore } from "./draft-store";
import {
  EditorContext,
  useEditor,
  type EditorContextValue,
  type EditorUi,
  type InspectorTab,
  type PreviewMode,
  type ReframeMemory,
  type Selection,
  type SourceInfo,
} from "./editor-context";
import { EditorHeader } from "./editor-header";
import { FragmentDialog } from "./fragment-dialog";
import { Inspector } from "./inspector/inspector";
import { PlayerController } from "./player-controller";
import { SubtitleFontFaces } from "./preview/font-faces";
import { PreviewPanel } from "./preview/preview-panel";
import { SourcePanel } from "./source/source-panel";
import { TimelinePanel } from "./timeline/timeline";
import { UnsavedChangesGuard } from "./unsaved-guard";
import { useClipJobs } from "./use-clip-jobs";
import { useEditorActions } from "./use-editor-actions";
import { useEditorShortcuts } from "./use-editor-shortcuts";

/** Clip editor route body: loads the clip and its project, then mounts the workspace. */
export function ClipEditor({ projectId, clipId }: { projectId: string; clipId: string }) {
  const clipQ = useClip(clipId);
  const projectQ = useProject(clipQ.data?.project_id ?? projectId);

  if (clipQ.isPending || (projectQ.isPending && !projectQ.isError)) return <EditorSkeleton />;
  if (clipQ.isError) {
    return (
      <EditorMessage>
        <ErrorState
          error={clipQ.error}
          title={(clipQ.error as { code?: string }).code === "not_found" ? "Clip not found" : undefined}
          onRetry={() => void clipQ.refetch()}
          retrying={clipQ.isFetching}
        >
          <Button variant="ghost" asChild>
            <Link href={`/projects/${projectId}`}>
              <ArrowLeft aria-hidden /> Back to project
            </Link>
          </Button>
        </ErrorState>
      </EditorMessage>
    );
  }
  if (projectQ.isError || !projectQ.data) {
    return (
      <EditorMessage>
        <ErrorState error={projectQ.error} onRetry={() => void projectQ.refetch()} retrying={projectQ.isFetching} />
      </EditorMessage>
    );
  }
  const project = projectQ.data;
  const info = project.media_info;
  if (!project.source_video_url || !info) {
    return (
      <EditorMessage>
        <EmptyState
          icon={Film}
          title="The source video isn't available"
          description="The project's video hasn't been imported yet or its file was removed. Open the project to check its processing status."
        >
          <Button variant="outline" asChild>
            <Link href={`/projects/${project.id}`}>
              <ArrowLeft aria-hidden /> Open project
            </Link>
          </Button>
        </EmptyState>
      </EditorMessage>
    );
  }
  return <EditorWorkspace key={clipQ.data.id} clip={clipQ.data} project={project} />;
}

function EditorMessage({ children }: { children: ReactNode }) {
  return <div className="mx-auto flex min-h-[70svh] w-full max-w-xl items-center px-4 py-10">{children}</div>;
}

function EditorSkeleton() {
  return (
    <div className="flex flex-col xl:h-[calc(100svh-var(--nav-height))]" aria-busy="true" aria-label="Loading editor">
      <div className="flex h-14 items-center gap-3 border-b border-border bg-surface px-4">
        <Skeleton className="size-7 rounded-md" />
        <div className="space-y-1.5">
          <Skeleton className="h-3.5 w-48" />
          <Skeleton className="h-2.5 w-28" />
        </div>
        <div className="ml-auto flex gap-2">
          <Skeleton className="h-7 w-28" />
          <Skeleton className="h-7 w-20" />
        </div>
      </div>
      <div className="grid min-h-0 flex-1 gap-px bg-border md:grid-cols-[minmax(0,1fr)_minmax(260px,32%)] xl:grid-cols-[minmax(0,1fr)_minmax(300px,28%)_360px]">
        <div className="flex min-h-[260px] items-center justify-center bg-surface p-6">
          <Skeleton className="aspect-video w-full max-w-3xl" />
        </div>
        <div className="flex min-h-[420px] items-center justify-center bg-surface p-6">
          <Skeleton className="aspect-[9/16] h-full max-h-[560px] rounded-lg" />
        </div>
        <div className="hidden space-y-4 bg-surface p-4 xl:block">
          <Skeleton className="h-8 w-full" />
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-10 w-full" />
          ))}
        </div>
      </div>
      <div className="space-y-2 border-t border-border bg-surface p-3">
        <Skeleton className="h-7 w-72" />
        <Skeleton className="h-36 w-full" />
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ workspace
function EditorWorkspace({ clip, project }: { clip: ClipRead; project: ProjectRead }) {
  const qc = useQueryClient();
  const clipQ = useClip(clip.id);
  const transcriptQ = useTranscript(project.id, { enabled: project.media_info?.has_audio ?? false });
  const scenesQ = useScenes(project.id);
  const waveformQ = useWaveform(project.id, { enabled: project.media_info?.has_audio ?? false });
  const fontsQ = useFonts();
  const presetsQ = useSubtitlePresets();
  const info = project.media_info as NonNullable<ProjectRead["media_info"]>;

  const [store] = useState(
    () =>
      new ClipDraftStore(clip, {
        save: (id, patch) => api.clips.update(id, patch),
        onSaved: (saved) => {
          if (!upsertClip(qc, saved)) invalidateProjectClips(qc, saved.project_id);
        },
        sourceDuration: info.duration,
      }),
  );
  const [controller] = useState(() => new PlayerController());
  // another player started (clip card, fragment picker…): only one plays at a time
  useOnSoloPlay(useCallback(() => controller.pause(), [controller]));

  // server snapshots (WebSocket clip.updated, refetches) → draft
  useEffect(() => {
    if (clipQ.data) store.receiveServer(clipQ.data);
  }, [clipQ.data, store]);

  useEffect(() => {
    controller.setFps(info.fps);
    return () => controller.dispose();
  }, [controller, info.fps]);

  // the player plays the draft's output timeline (segments) at the clip volume
  useEffect(() => {
    const sync = () => {
      const d = store.getState().draft;
      controller.setSegments(d.segments);
      controller.setVolume(d.volume);
    };
    sync();
    return store.subscribe(sync);
  }, [store, controller]);

  // ---------------------------------------------------------------- UI state
  const [tab, setTab] = useState<InspectorTab>("clip");
  const [selectedCueId, setSelectedCueId] = useState<number | null>(null);
  const [selectedKeyframe, setSelectedKeyframe] = useState<number | null>(null);
  const [showSafeZones, setShowSafeZones] = useState(false);
  const [previewMode, setPreviewMode] = useState<PreviewMode>("live");
  const [reframeMemory, setReframeMemory] = useState<Partial<Record<ReframeMethod, ReframeMemory>>>({});
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [selection, setSelection] = useState<Selection>(null);
  const [editingOverlayId, setEditingOverlayId] = useState<string | null>(null);
  const [fragmentOpen, setFragmentOpen] = useState(false);
  const rememberReframe = useCallback(
    (method: ReframeMethod, memory: ReframeMemory) => setReframeMemory((m) => ({ ...m, [method]: memory })),
    [],
  );

  const ui = useMemo<EditorUi>(
    () => ({
      tab,
      setTab,
      selectedCueId,
      setSelectedCueId,
      selectedKeyframe,
      setSelectedKeyframe,
      showSafeZones,
      setShowSafeZones,
      previewMode,
      setPreviewMode,
      reframeMemory,
      rememberReframe,
      selection,
      setSelection,
      editingOverlayId,
      setEditingOverlayId,
      fragmentOpen,
      setFragmentOpen,
    }),
    [tab, selectedCueId, selectedKeyframe, showSafeZones, previewMode, reframeMemory, rememberReframe, selection, editingOverlayId, fragmentOpen],
  );

  const jobs = useClipJobs(store, clip.id, () => setPreviewMode("rendered"));

  const source = useMemo<SourceInfo>(
    () => ({
      url: mediaUrl(project.source_video_url as string),
      width: info.width,
      height: info.height,
      duration: info.duration,
      fps: info.fps > 0 ? info.fps : 30,
      hasAudio: info.has_audio,
    }),
    [project.source_video_url, info.width, info.height, info.duration, info.fps, info.has_audio],
  );

  const value: EditorContextValue = {
    store,
    controller,
    project,
    source,
    transcript: transcriptQ.data,
    scenes: scenesQ.data,
    waveform: waveformQ.data,
    fonts: fontsQ.data ?? [],
    presets: presetsQ.data,
    ui,
    jobs,
  };

  return (
    <EditorContext.Provider value={value}>
      <SubtitleFontFaces fonts={fontsQ.data ?? []} />
      <UnsavedChangesGuard store={store} />
      <ShortcutsBinding onOpenHelp={() => setShortcutsOpen(true)} />
      <FragmentDialog />
      <div className="flex flex-col xl:h-[calc(100svh-var(--nav-height))] xl:overflow-hidden">
        <EditorHeader shortcutsOpen={shortcutsOpen} onShortcutsOpenChange={setShortcutsOpen} />
        <div className="grid min-h-0 flex-1 gap-px bg-border md:grid-cols-[minmax(0,1fr)_minmax(260px,36%)] xl:grid-cols-[minmax(0,1fr)_minmax(280px,27%)_minmax(340px,380px)] xl:grid-rows-[minmax(0,1fr)_auto]">
          <div className="order-2 flex min-h-0 min-w-0 flex-col md:order-none md:col-start-1 md:row-start-1">
            <SourcePanel />
          </div>
          <div className="order-1 flex min-h-0 min-w-0 flex-col md:order-none md:col-start-2 md:row-start-1">
            <PreviewPanel />
          </div>
          <div className="order-3 min-w-0 md:order-none md:col-span-2 md:row-start-2">
            <TimelinePanel onOpenShortcuts={() => setShortcutsOpen(true)} />
          </div>
          <div className="order-4 flex min-h-0 min-w-0 flex-col md:order-none md:col-span-2 md:row-start-3 xl:col-span-1 xl:col-start-3 xl:row-span-2 xl:row-start-1">
            <Inspector />
          </div>
        </div>
      </div>
    </EditorContext.Provider>
  );
}

/** Global keyboard shortcuts (needs the editor context for actions). */
function ShortcutsBinding({ onOpenHelp }: { onOpenHelp: () => void }) {
  const { controller, store, ui } = useEditor();
  const actions = useEditorActions();
  useEditorShortcuts({
    controller,
    store,
    actions,
    selectedKeyframe: ui.selectedKeyframe,
    hasSelection: ui.selection !== null,
    toggleSafeZones: () => ui.setShowSafeZones(!ui.showSafeZones),
    openHelp: onOpenHelp,
    openFragment: () => ui.setFragmentOpen(true),
    clearSelection: () => ui.setSelection(null),
  });
  return null;
}
