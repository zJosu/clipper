"use client";

import { AlertTriangle, CheckCircle2, Download, FileDown, Loader2, X } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { mediaUrl } from "@/lib/api/client";
import { ASPECT_RATIO_LABELS, ASPECT_RATIOS, RESOLUTION_LABELS, RESOLUTIONS } from "@/lib/api/constants";
import { useCancelJob } from "@/lib/api/hooks";
import type { AspectRatio, Resolution } from "@/lib/api/types";
import { relativeTime } from "@/lib/format";
import { outputSize } from "@/lib/geometry";
import { cn } from "@/lib/utils";

import { useDraft, useDraftState, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { FieldLabel, Section, SwitchRow } from "./fields";

export function ExportTab() {
  const { store, source, project, jobs } = useEditor();
  const { base } = useDraftState();
  const draft = useDraft();
  const actions = useEditorActions();
  const cancel = useCancelJob();
  const es = draft.export_settings;
  const out = outputSize(es.aspect_ratio, es.resolution);
  const notesId = useId();
  const attrId = useId();
  const reviewId = useId();
  const upscale = Math.min(out.w, out.h) > Math.min(source.width, source.height);
  const job = jobs.exportJob;
  const exporting = jobs.exporting;
  const exportUrl = mediaUrl(base.export_url);

  return (
    <div>
      <Section title="Format">
        <div className="space-y-1.5">
          <FieldLabel>Aspect ratio</FieldLabel>
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={es.aspect_ratio}
            onValueChange={(v) => v && actions.patchExport({ aspect_ratio: v as AspectRatio })}
            className="grid w-full grid-cols-4"
            aria-label="Aspect ratio"
          >
            {ASPECT_RATIOS.map((a) => (
              <ToggleGroupItem key={a} value={a} className="text-xs tabular-nums" title={ASPECT_RATIO_LABELS[a]}>
                {a}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </div>
        <div className="space-y-1.5">
          <FieldLabel hint={`${out.w}×${out.h}`}>Resolution</FieldLabel>
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={es.resolution}
            onValueChange={(v) => v && actions.patchExport({ resolution: v as Resolution })}
            className="grid w-full grid-cols-3"
            aria-label="Resolution"
          >
            {RESOLUTIONS.map((r) => (
              <ToggleGroupItem key={r} value={r} className="text-xs">
                {RESOLUTION_LABELS[r]}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
          {upscale ? (
            <p className="text-[11px] text-warning">
              Larger than the source ({source.width}×{source.height}): the image is upscaled, not sharper.
            </p>
          ) : null}
        </div>
      </Section>

      <Section title="Subtitles & files">
        <SwitchRow
          label="Burn subtitles into the video"
          description={draft.subtitles_enabled ? undefined : "Subtitles are turned off in the Subtitles tab."}
          checked={es.burn_subtitles}
          onCheckedChange={(v) => actions.patchExport({ burn_subtitles: v })}
        />
        <SwitchRow label="SRT file" description="Plain captions for platform upload." checked={es.export_srt} onCheckedChange={(v) => actions.patchExport({ export_srt: v })} />
        <SwitchRow label="ASS file" description="Styled captions for other editors." checked={es.export_ass} onCheckedChange={(v) => actions.patchExport({ export_ass: v })} />
      </Section>

      <Section title="Attribution" description="Credit the original creator. Saved next to the MP4 as a text file.">
        <SwitchRow
          label="Include attribution file"
          checked={es.include_attribution}
          onCheckedChange={(v) => actions.patchExport({ include_attribution: v })}
        />
        <div className="space-y-1.5">
          <FieldLabel htmlFor={attrId} hint={`${draft.attribution_text.length}/4000`}>
            Attribution text
          </FieldLabel>
          <Textarea
            id={attrId}
            value={draft.attribution_text}
            maxLength={4000}
            rows={4}
            onChange={(e) => store.update("attribution_text", e.target.value)}
            className="font-mono text-xs"
          />
          {project.attribution && draft.attribution_text !== project.attribution.text ? (
            <Button
              size="xs"
              variant="ghost"
              className="text-muted-foreground"
              onClick={() => store.update("attribution_text", project.attribution?.text ?? "")}
            >
              Reset to the suggested attribution
            </Button>
          ) : null}
        </div>
      </Section>

      <Section
        title="Your contribution"
        description="Add your original narration or analysis. Transformative commentary is what makes a clip yours."
      >
        <Textarea
          id={notesId}
          value={draft.creator_notes}
          maxLength={10000}
          rows={4}
          placeholder="Add your original narration or analysis…"
          onChange={(e) => store.update("creator_notes", e.target.value)}
          aria-label="Creator notes"
        />
      </Section>

      <Section title="Export">
        <div
          className={cn(
            "flex items-start gap-3 rounded-lg border px-3 py-2.5 transition-colors",
            draft.reviewed ? "border-success/30 bg-success/8" : "border-border bg-surface-2/40",
          )}
        >
          <Checkbox
            id={reviewId}
            checked={draft.reviewed}
            onCheckedChange={(v) => store.update("reviewed", v === true)}
            className="mt-0.5"
          />
          <Label htmlFor={reviewId} className="block text-[13px] leading-snug font-normal text-foreground">
            I reviewed this clip
            <span className="mt-0.5 block text-xs text-muted-foreground">
              I watched it, checked framing and captions, and I have the rights to publish it.
            </span>
          </Label>
        </div>

        {exporting && job ? (
          <div className="space-y-2 rounded-lg border border-border bg-surface-2/40 p-3">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="flex min-w-0 items-center gap-2">
                <Loader2 className="size-3.5 shrink-0 animate-spin text-primary" aria-hidden />
                <span className="truncate">{job.message || (job.status === "queued" ? "Waiting in queue…" : "Exporting…")}</span>
              </span>
              <span className="font-medium tabular-nums">{Math.round(job.progress * 100)}%</span>
            </div>
            <Progress value={job.progress * 100} className="h-1" />
            <Button size="xs" variant="ghost" className="text-muted-foreground" onClick={() => cancel.mutate(job.id)} disabled={cancel.isPending}>
              <X aria-hidden /> Cancel export
            </Button>
          </div>
        ) : (
          <Button className="w-full" size="lg" disabled={!draft.reviewed || exporting} onClick={() => void jobs.startExport()}>
            {exporting ? <Loader2 className="animate-spin" aria-hidden /> : <FileDown aria-hidden />}
            Export MP4 · {out.w}×{out.h}
          </Button>
        )}
        {!draft.reviewed ? (
          <p className="text-[11px] text-muted-foreground">Confirm the review above to enable the export.</p>
        ) : null}
        {job?.status === "failed" ? (
          <p className="flex gap-1.5 text-xs text-destructive">
            <AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />
            {job.error?.message ?? "The export failed."}
          </p>
        ) : null}

        {exportUrl && !exporting ? (
          <div className="flex items-center gap-3 rounded-lg border border-success/25 bg-success/8 px-3 py-2.5">
            <CheckCircle2 className="size-4 shrink-0 text-success" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium">Export ready</p>
              <p className="text-[11px] text-muted-foreground">
                {base.exported_at ? `Exported ${relativeTime(base.exported_at)}` : "Latest export"}
              </p>
            </div>
            <Button size="sm" asChild>
              <a href={exportUrl} download>
                <Download aria-hidden /> Download
              </a>
            </Button>
          </div>
        ) : null}
      </Section>
    </div>
  );
}
