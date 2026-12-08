"use client";

import { Loader2, Palette, Settings2, ThumbsDown, ThumbsUp, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { useCallback, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useApplyTemplate, useTemplates } from "@/lib/api/hooks";
import type { ClipRead } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { ExportSelectedButton, useBatchClipStatus } from "./clip-actions";

/**
 * Multi-select state over a list of visible clips. Selected ids that are no longer visible
 * (filtered out / deleted) are ignored rather than kept invisibly selected.
 */
export function useClipSelection(visible: ClipRead[]) {
  const [ids, setIds] = useState<ReadonlySet<string>>(() => new Set());
  const selected = useMemo(() => visible.filter((c) => ids.has(c.id)), [visible, ids]);
  const allSelected = visible.length > 0 && selected.length === visible.length;

  const toggle = useCallback((id: string, on: boolean) => {
    setIds((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const selectAll = useCallback((on: boolean) => setIds(on ? new Set(visible.map((c) => c.id)) : new Set()), [visible]);
  const clear = useCallback(() => setIds(new Set()), []);

  return { selected, isSelected: (id: string) => ids.has(id), toggle, selectAll, clear, allSelected };
}

export type ClipSelection = ReturnType<typeof useClipSelection>;

/** "Select all" checkbox with count. */
export function SelectAllCheckbox({ selection, total }: { selection: ClipSelection; total: number }) {
  const some = selection.selected.length > 0 && !selection.allSelected;
  return (
    <label className="flex h-8 cursor-pointer items-center gap-2 rounded-lg border border-input px-2.5 text-sm transition-colors hover:bg-input/30 has-disabled:cursor-not-allowed has-disabled:opacity-50">
      <Checkbox
        checked={selection.allSelected ? true : some ? "indeterminate" : false}
        onCheckedChange={(c) => selection.selectAll(c === true)}
        disabled={total === 0}
        aria-label="Select all clips"
      />
      <span className="text-muted-foreground tabular-nums">
        {selection.selected.length > 0 ? `${selection.selected.length} selected` : "Select all"}
      </span>
    </label>
  );
}

/** Floating action bar for the selected clips: approve / reject / export. */
export function BatchActionBar({ selection }: { selection: ClipSelection }) {
  const { run, pendingStatus } = useBatchClipStatus();
  const count = selection.selected.length;
  if (count === 0) return null;
  return (
    <div className="pointer-events-none sticky bottom-4 z-20 flex justify-center">
      <div
        className={cn(
          "pointer-events-auto flex animate-fade-in-up flex-wrap items-center gap-1.5 rounded-xl border border-border bg-popover/95 p-1.5 pl-3 shadow-2xl shadow-black/40 backdrop-blur",
        )}
        role="toolbar"
        aria-label="Selected clips actions"
      >
        <span className="mr-1 text-sm font-medium tabular-nums">
          {count} clip{count === 1 ? "" : "s"}
        </span>
        <Button
          variant="ghost"
          size="sm"
          disabled={!!pendingStatus}
          onClick={() => void run(selection.selected, "approved")}
        >
          {pendingStatus === "approved" ? <Loader2 className="animate-spin" aria-hidden /> : <ThumbsUp aria-hidden />}
          Approve
        </Button>
        <Button
          variant="ghost"
          size="sm"
          disabled={!!pendingStatus}
          onClick={() => void run(selection.selected, "rejected")}
        >
          {pendingStatus === "rejected" ? <Loader2 className="animate-spin" aria-hidden /> : <ThumbsDown aria-hidden />}
          Reject
        </Button>
        <ApplyTemplateMenu clips={selection.selected} />
        <ExportSelectedButton clips={selection.selected} onStarted={selection.clear} />
        <Button variant="ghost" size="icon-sm" onClick={selection.clear} aria-label="Clear selection">
          <X />
        </Button>
      </div>
    </div>
  );
}

/** Max clip ids per POST /api/templates/apply (ApplyTemplateRequest.clip_ids). */
const APPLY_MAX = 200;

/** Apply a brand template to the selected clips (subtitle/hook style, framing, transitions, branding). */
export function ApplyTemplateMenu({ clips }: { clips: ClipRead[] }) {
  const templates = useTemplates();
  const apply = useApplyTemplate({ silent: true });
  const run = async (templateId: string, name: string) => {
    const ids = clips.map((c) => c.id);
    let updated = 0;
    try {
      for (let i = 0; i < ids.length; i += APPLY_MAX) {
        const res = await apply.mutateAsync({ template_id: templateId, clip_ids: ids.slice(i, i + APPLY_MAX) });
        updated += res.length;
      }
      toast.success(`“${name}” applied to ${updated} clip${updated === 1 ? "" : "s"}`, {
        description: "Previews are re-rendered with the new style.",
      });
    } catch (err) {
      toast.error("Couldn't apply the template", { description: err instanceof Error ? err.message : undefined });
    }
  };
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" disabled={apply.isPending}>
          {apply.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Palette aria-hidden />}
          Apply template
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="center" side="top" className="w-56">
        <DropdownMenuLabel>Brand templates</DropdownMenuLabel>
        {templates.isLoading ? (
          <DropdownMenuItem disabled>
            <Loader2 className="animate-spin" aria-hidden />
            Loading…
          </DropdownMenuItem>
        ) : templates.data?.length ? (
          templates.data.map((t) => (
            <DropdownMenuItem key={t.id} onSelect={() => void run(t.id, t.name)}>
              <Palette aria-hidden />
              <span className="truncate">{t.name}</span>
            </DropdownMenuItem>
          ))
        ) : (
          <DropdownMenuItem disabled>No templates yet</DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/templates">
            <Settings2 aria-hidden />
            Manage templates
          </Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
