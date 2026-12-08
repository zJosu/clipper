"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { useExportClip, useJob, useRenderPreview } from "@/lib/api/hooks";
import { queryKeys } from "@/lib/api/keys";
import type { JobRead } from "@/lib/api/types";

import type { ClipDraftStore } from "./draft-store";
import type { ClipJobs } from "./editor-context";

interface JobIds {
  preview?: string;
  export?: string;
}

const storageKey = (clipId: string) => `clipstudio:clip-jobs:${clipId}`;

function readIds(clipId: string): JobIds {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.sessionStorage.getItem(storageKey(clipId));
    return raw ? (JSON.parse(raw) as JobIds) : {};
  } catch {
    return {};
  }
}

function writeIds(clipId: string, ids: JobIds): void {
  try {
    window.sessionStorage.setItem(storageKey(clipId), JSON.stringify(ids));
  } catch {
    /* storage unavailable: tracking only lasts for this page */
  }
}

/**
 * Preview-render and export jobs started from this editor. Job ids survive reloads (sessionStorage); progress comes
 * from the job cache that WebSocket `job.updated` events keep fresh (polling fallback in useJob).
 */
export function useClipJobs(store: ClipDraftStore, clipId: string, onPreviewReady: () => void): ClipJobs {
  const qc = useQueryClient();
  const [ids, setIds] = useState<JobIds>(() => readIds(clipId));
  const previewQ = useJob(ids.preview);
  const exportQ = useJob(ids.export);
  const renderMut = useRenderPreview();
  const exportMut = useExportClip();

  const setJob = (kind: keyof JobIds, job: JobRead) => {
    setIds((prev) => {
      const next = { ...prev, [kind]: job.id };
      writeIds(clipId, next);
      return next;
    });
  };

  // react to terminal transitions of the tracked jobs (refresh the clip; notify)
  const lastStatus = useRef<Record<string, string>>({});
  const onReadyRef = useRef(onPreviewReady);
  useEffect(() => {
    onReadyRef.current = onPreviewReady;
  });
  useEffect(() => {
    for (const [kind, job] of [
      ["preview", previewQ.data],
      ["export", exportQ.data],
    ] as const) {
      if (!job) continue;
      const prev = lastStatus.current[job.id];
      lastStatus.current[job.id] = job.status;
      if (prev === undefined || prev === job.status) continue;
      if (job.status === "succeeded") {
        void qc.invalidateQueries({ queryKey: queryKeys.clip(clipId) });
        if (kind === "preview") {
          toast.success("Preview rendered", {
            description: "The rendered preview shows the real FFmpeg output.",
            action: { label: "Show", onClick: () => onReadyRef.current() },
          });
        } else {
          toast.success("Export finished", { description: "Your MP4 is ready to download." });
        }
      } else if (job.status === "failed") {
        toast.error(kind === "preview" ? "Preview render failed" : "Export failed", {
          description: job.error?.message ?? job.message,
        });
      }
    }
  }, [previewQ.data, exportQ.data, qc, clipId]);

  const renderPreview = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Changes not saved", { description: store.getState().error?.message ?? "Fix the errors and retry." });
      return;
    }
    try {
      setJob("preview", await renderMut.mutateAsync(clipId));
    } catch {
      /* toast shown by the global mutation handler */
    }
  };

  const startExport = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Changes not saved", { description: store.getState().error?.message ?? "Fix the errors and retry." });
      return;
    }
    try {
      setJob("export", await exportMut.mutateAsync({ id: clipId, settings: store.getState().draft.export_settings }));
    } catch {
      /* toast shown by the global mutation handler */
    }
  };

  const active = (j: JobRead | undefined) => !!j && (j.status === "queued" || j.status === "running");
  return {
    preview: previewQ.data,
    exportJob: exportQ.data,
    renderPreview,
    startExport,
    rendering: renderMut.isPending || active(previewQ.data),
    exporting: exportMut.isPending || active(exportQ.data),
  };
}
