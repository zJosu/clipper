"use client";

import { Download, Loader2, PenLine } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { Thumbnail } from "@/components/project/thumbnail";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toErrorInfo } from "@/lib/api/client";
import { LIMITS } from "@/lib/api/constants";
import { useBatchExport, useExportClip, useUpdateClip } from "@/lib/api/hooks";
import type { ClipRead, ClipStatus } from "@/lib/api/types";
import { formatDuration } from "@/lib/format";

export function editorHref(clip: Pick<ClipRead, "id" | "project_id">): string {
  return `/projects/${clip.project_id}/clips/${clip.id}`;
}

const STATUS_VERB: Partial<Record<ClipStatus, string>> = {
  approved: "approved",
  rejected: "rejected",
  proposed: "reset to proposed",
};

/** PATCH the status of several clips in parallel and summarize the outcome in a toast. */
export function useBatchClipStatus() {
  const update = useUpdateClip({ silent: true });
  const [pendingStatus, setPendingStatus] = useState<ClipStatus | null>(null);

  const run = async (clips: ClipRead[], status: ClipStatus): Promise<void> => {
    // exported clips keep their status when approving (they are already past approval)
    const targets = clips.filter((c) => c.status !== status && !(status === "approved" && c.status === "exported"));
    if (targets.length === 0) {
      toast.info(`Selected clips are already ${STATUS_VERB[status] ?? status}`);
      return;
    }
    setPendingStatus(status);
    const results = await Promise.allSettled(targets.map((c) => update.mutateAsync({ id: c.id, patch: { status } })));
    setPendingStatus(null);
    const failed = results.filter((r): r is PromiseRejectedResult => r.status === "rejected");
    if (failed.length === 0) {
      toast.success(`${targets.length} clip${targets.length === 1 ? "" : "s"} ${STATUS_VERB[status] ?? status}`);
    } else {
      toast.error(`${failed.length} of ${targets.length} clips couldn't be updated`, {
        description: toErrorInfo(failed[0].reason).message,
      });
    }
  };

  return { run, pendingStatus };
}

/** Start export jobs for reviewed clips (one job per clip, or batches of ≤100). */
export function useStartExport() {
  const router = useRouter();
  const single = useExportClip({ silent: true });
  const batch = useBatchExport({ silent: true });
  const [pending, setPending] = useState(false);

  const start = async (clips: ClipRead[]): Promise<boolean> => {
    if (clips.length === 0) return false;
    setPending(true);
    try {
      if (clips.length === 1) {
        await single.mutateAsync({ id: clips[0].id });
      } else {
        for (let i = 0; i < clips.length; i += LIMITS.batchExportMax) {
          const chunk = clips.slice(i, i + LIMITS.batchExportMax);
          await batch.mutateAsync({ clip_ids: chunk.map((c) => c.id) });
        }
      }
      toast.success(clips.length === 1 ? "Export started" : `Export of ${clips.length} clips started`, {
        description: "Rendering runs in the background at full quality.",
        action: { label: "View queue", onClick: () => router.push("/queue") },
      });
      return true;
    } catch (err) {
      const info = toErrorInfo(err);
      toast.error(info.code === "not_reviewed" ? "Review the clips before exporting" : "Couldn't start the export", {
        description: info.message,
      });
      return false;
    } finally {
      setPending(false);
    }
  };

  return { start, pending };
}

export interface ExportSelectedButtonProps {
  clips: ClipRead[];
  onStarted?: () => void;
  size?: "sm" | "default";
}

/**
 * Export the given clips. Export requires human review: when some clips are not reviewed yet,
 * a dialog lists them with links to the editor and offers to export only the reviewed ones.
 */
export function ExportSelectedButton({ clips, onStarted, size = "sm" }: ExportSelectedButtonProps) {
  const [open, setOpen] = useState(false);
  const { start, pending } = useStartExport();
  const reviewed = clips.filter((c) => c.reviewed);
  const unreviewed = clips.filter((c) => !c.reviewed);

  const exportReviewed = async () => {
    const ok = await start(reviewed);
    if (ok) {
      setOpen(false);
      onStarted?.();
    }
  };

  return (
    <>
      <Button
        size={size}
        disabled={clips.length === 0 || pending}
        onClick={() => (unreviewed.length > 0 ? setOpen(true) : void exportReviewed())}
      >
        {pending ? <Loader2 className="animate-spin" aria-hidden /> : <Download aria-hidden />}
        Export{clips.length > 1 ? ` ${clips.length}` : ""}
      </Button>
      <Dialog open={open} onOpenChange={(o) => !pending && setOpen(o)}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>
              {unreviewed.length} clip{unreviewed.length === 1 ? " needs" : "s need"} review before export
            </DialogTitle>
            <DialogDescription>
              Exporting requires a human review of each clip: check the cut, framing, subtitles and attribution in the
              editor, then mark it as reviewed.
            </DialogDescription>
          </DialogHeader>
          <ul className="-mx-1 max-h-72 space-y-1 overflow-y-auto px-1">
            {unreviewed.map((c) => (
              <li key={c.id} className="flex items-center gap-3 rounded-lg border border-border bg-surface-2/40 p-2">
                <Thumbnail src={c.thumbnail_url} alt="" className="h-12 w-9 shrink-0 rounded" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{c.title}</p>
                  <p className="text-xs text-muted-foreground tabular-nums">
                    {formatDuration(c.duration)}
                    {c.project_title ? ` · ${c.project_title}` : ""}
                  </p>
                </div>
                <Button variant="outline" size="sm" asChild>
                  <Link href={editorHref(c)}>
                    <PenLine aria-hidden />
                    Review
                  </Link>
                </Button>
              </li>
            ))}
          </ul>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setOpen(false)} disabled={pending}>
              Close
            </Button>
            {reviewed.length > 0 ? (
              <Button onClick={() => void exportReviewed()} disabled={pending}>
                {pending ? <Loader2 className="animate-spin" aria-hidden /> : <Download aria-hidden />}
                Export {reviewed.length} reviewed clip{reviewed.length === 1 ? "" : "s"}
              </Button>
            ) : null}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
