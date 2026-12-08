"use client";

import { ChevronDown, Loader2, RefreshCw } from "lucide-react";
import { useId, useState } from "react";

import { InstructionsField } from "@/components/dashboard/instructions-field";
import { GenerationSettingsForm } from "@/components/settings/generation-settings-form";
import { summarizeSettings } from "@/components/settings/summary";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { useReanalyzeProject } from "@/lib/api/hooks";
import type { GenerationSettings, ProjectRead } from "@/lib/api/types";
import { cn } from "@/lib/utils";

function ReanalyzeForm({ project, onDone }: { project: ProjectRead; onDone: () => void }) {
  const [instructions, setInstructions] = useState(project.instructions);
  const [settings, setSettings] = useState<GenerationSettings>(project.settings);
  const [replace, setReplace] = useState(true);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const replaceId = useId();
  const reanalyze = useReanalyzeProject();

  const submit = () =>
    reanalyze.mutate(
      {
        id: project.id,
        body: { instructions: instructions.trim(), settings, replace_existing: replace },
      },
      { onSuccess: onDone },
    );

  return (
    <>
      <div className="-mx-4 max-h-[min(65vh,640px)] space-y-5 overflow-y-auto px-4">
        <InstructionsField value={instructions} onChange={setInstructions} disabled={reanalyze.isPending} />

        <Collapsible open={settingsOpen} onOpenChange={setSettingsOpen} className="rounded-xl border border-border">
          <CollapsibleTrigger asChild>
            <button
              type="button"
              className="flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-left transition-colors hover:bg-surface-2/40 focus-visible:ring-3 focus-visible:ring-ring/50 outline-none"
            >
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium">Generation settings</span>
                <span className="block truncate text-xs text-muted-foreground">{summarizeSettings(settings).join(" · ")}</span>
              </span>
              <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground transition-transform duration-200", settingsOpen && "rotate-180")} aria-hidden />
            </button>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <div className="border-t border-border p-3.5">
              <GenerationSettingsForm value={settings} onChange={setSettings} disabled={reanalyze.isPending} compact />
            </div>
          </CollapsibleContent>
        </Collapsible>

        <div className="flex items-start justify-between gap-4 rounded-lg border border-border bg-surface-2/40 px-3 py-2.5">
          <label htmlFor={replaceId} className="cursor-pointer">
            <span className="block text-[13px] font-medium">Replace current proposals</span>
            <span className="block text-xs text-muted-foreground">
              Removes AI/signal clips that weren&apos;t exported. Manual and exported clips are always kept.
            </span>
          </label>
          <Switch id={replaceId} checked={replace} onCheckedChange={setReplace} disabled={reanalyze.isPending} />
        </div>
        <p className="text-xs text-muted-foreground">
          Transcription, scenes and audio analysis are reused from cache — only analysis, selection and previews run
          again.
        </p>
      </div>
      <DialogFooter>
        <Button variant="ghost" onClick={onDone} disabled={reanalyze.isPending}>
          Cancel
        </Button>
        <Button onClick={submit} disabled={reanalyze.isPending || settings.max_duration <= settings.min_duration}>
          {reanalyze.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}
          Re-analyze
        </Button>
      </DialogFooter>
    </>
  );
}

/** "Re-analyze with new instructions" → POST /api/projects/{id}/reanalyze. */
export function ReanalyzeDialog({ project, disabled }: { project: ProjectRead; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" disabled={disabled}>
          <RefreshCw aria-hidden />
          Re-analyze
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Re-analyze with new instructions</DialogTitle>
          <DialogDescription>Find a different set of clips in the same video.</DialogDescription>
        </DialogHeader>
        {/* mounted only while open so the form starts from the project's current values */}
        {open ? <ReanalyzeForm project={project} onDone={() => setOpen(false)} /> : null}
      </DialogContent>
    </Dialog>
  );
}
