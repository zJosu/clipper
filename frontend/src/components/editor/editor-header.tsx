"use client";

import { AlertCircle, Check, ChevronLeft, CloudUpload, FileDown, Keyboard, Loader2, RefreshCw } from "lucide-react";
import Link from "next/link";

import { Kbd, StatusBadge } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

import { useDraftState, useEditor } from "./editor-context";
import { SHORTCUT_GROUPS } from "./use-editor-shortcuts";

function SaveIndicator() {
  const { store } = useEditor();
  const { status, error, dirty } = useDraftState();
  if (status === "error") {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={() => store.retry()}
            className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-destructive transition-colors hover:bg-destructive/10"
          >
            <AlertCircle className="size-3.5" aria-hidden />
            Not saved · Retry
          </button>
        </TooltipTrigger>
        <TooltipContent className="max-w-xs">{error?.message ?? "The last save failed."}</TooltipContent>
      </Tooltip>
    );
  }
  const saving = status === "saving";
  const pending = status === "pending" || dirty.size > 0;
  return (
    <span
      role="status"
      aria-live="polite"
      className={cn(
        "flex items-center gap-1.5 px-2 text-xs text-muted-foreground transition-colors",
        (saving || pending) && "text-foreground/80",
      )}
    >
      {saving ? (
        <Loader2 className="size-3.5 animate-spin" aria-hidden />
      ) : pending ? (
        <CloudUpload className="size-3.5" aria-hidden />
      ) : (
        <Check className="size-3.5 text-success" aria-hidden />
      )}
      {saving ? "Saving…" : pending ? "Unsaved changes" : status === "saved" ? "Saved" : "All changes saved"}
    </span>
  );
}

export function EditorHeader({
  shortcutsOpen,
  onShortcutsOpenChange,
}: {
  shortcutsOpen: boolean;
  onShortcutsOpenChange: (open: boolean) => void;
}) {
  const { project, jobs, ui } = useEditor();
  const { draft, base } = useDraftState();
  return (
    <header className="flex min-h-14 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface px-3 py-2 sm:px-4">
      <Button variant="ghost" size="icon-sm" asChild>
        <Link href={`/projects/${project.id}`} aria-label={`Back to ${project.title}`}>
          <ChevronLeft aria-hidden />
        </Link>
      </Button>
      {/* min width: on phones the actions wrap to a second row instead of squeezing the title */}
      <div className="min-w-[11rem] flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <h1 className="truncate text-sm font-semibold text-foreground">{draft.title || "Untitled clip"}</h1>
          <StatusBadge status={draft.status} className="shrink-0" />
        </div>
        <p className="truncate text-[11px] text-muted-foreground">
          <Link href={`/projects/${project.id}`} className="hover:text-foreground">
            {project.title}
          </Link>
          {" · "}Clip #{base.rank}
        </p>
      </div>
      <div className="ml-auto flex items-center gap-1.5">
        <SaveIndicator />
        <ShortcutsPopover open={shortcutsOpen} onOpenChange={onShortcutsOpenChange} />
        <Button variant="outline" size="sm" onClick={() => void jobs.renderPreview()} disabled={jobs.rendering}>
          {jobs.rendering ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}
          <span className="sr-only sm:not-sr-only">{jobs.rendering ? "Rendering…" : "Render preview"}</span>
        </Button>
        <Button
          size="sm"
          onClick={() => ui.setTab("export")}
          className={cn(ui.tab === "export" && "ring-2 ring-primary/40")}
        >
          <FileDown aria-hidden />
          Export
        </Button>
      </div>
    </header>
  );
}

function ShortcutsPopover({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)" className="hidden sm:inline-flex">
          <Keyboard aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-[75svh] w-[min(92vw,560px)] overflow-y-auto p-4">
        <div className="mb-3">
          <p className="text-sm font-semibold">Keyboard shortcuts</p>
          <p className="text-xs text-muted-foreground">Active while the focus isn&apos;t in a text field.</p>
        </div>
        <div className="grid gap-x-8 gap-y-4 sm:grid-cols-2">
          {SHORTCUT_GROUPS.map((g) => (
            <div key={g.title}>
              <h3 className="mb-1.5 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{g.title}</h3>
              <ul className="space-y-1.5">
                {g.items.map((s) => (
                  <li key={s.label} className="flex items-center justify-between gap-3 text-xs">
                    <span className="text-foreground/90">{s.label}</span>
                    <span className="flex shrink-0 gap-1">
                      {s.keys.map((k) => (
                        <Kbd key={k}>{k}</Kbd>
                      ))}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}
