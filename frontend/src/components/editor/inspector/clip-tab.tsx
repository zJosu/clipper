"use client";

import { AudioWaveform, Check, Info, Locate, SquarePlus, Trash2, X } from "lucide-react";
import { toast } from "sonner";
import { useId, useState } from "react";

import { ScoreBadge, ScoreMeter, StatusBadge } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { ClipStatus } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { segmentOffsets, totalDuration, workToOriginal } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { MIN_SEGMENT_S, SILENCE_GAP_S, TRANSITION_LABELS, transcriptWords, trimSegment } from "../composition";
import { useDraft, useDraftState, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { FieldLabel, Section, TimeField } from "./fields";

/** Categories produced by the analysis (backend services/semantic.py CATEGORIES). */
const CATEGORIES = [
  "news",
  "reveal",
  "curiosity",
  "surprising",
  "explanation",
  "controversial",
  "qa",
  "comparison",
  "theory",
  "emotional",
  "visual",
  "gameplay",
  "funny",
  "other",
];

const ORIGIN_LABELS = { ai: "AI selection", signals: "Audio/visual signals", manual: "Manual clip" } as const;

export function ClipTab() {
  const { store } = useEditor();
  const { base } = useDraftState();
  const draft = useDraft();
  const titleId = useId();
  const descId = useId();
  const catId = useId();
  const tagsId = useId();
  const [tagsText, setTagsText] = useState<string | null>(null);
  const scores = base.scores;
  const scored = base.origin !== "manual";

  const commitTags = () => {
    if (tagsText === null) return;
    const tags = [
      ...new Set(
        tagsText
          .split(/[\s,]+/)
          .map((t) => t.replace(/^#+/, "").trim())
          .filter(Boolean),
      ),
    ];
    store.update("hashtags", tags);
    setTagsText(null);
  };


  return (
    <div>
      <Section
        title="Review"
        description="Approve the clips you want to publish. Rejected clips stay in the project."
        action={<StatusBadge status={draft.status} />}
      >
        {draft.status === "exported" ? (
          <p className="text-xs text-muted-foreground">
            Exported {base.exported_at ? new Date(base.exported_at).toLocaleString() : ""}. Changing the status keeps the
            exported file.
          </p>
        ) : null}
        <ToggleGroup
          type="single"
          variant="outline"
          size="sm"
          value={draft.status === "exported" ? "" : draft.status}
          onValueChange={(v) => v && store.update("status", v as ClipStatus)}
          className="w-full"
          aria-label="Clip status"
        >
          <ToggleGroupItem value="approved" className="flex-1 gap-1.5 text-xs data-[state=on]:text-success">
            <Check className="size-3.5" aria-hidden /> Approve
          </ToggleGroupItem>
          <ToggleGroupItem value="proposed" className="flex-1 text-xs">
            Undecided
          </ToggleGroupItem>
          <ToggleGroupItem value="rejected" className="flex-1 gap-1.5 text-xs data-[state=on]:text-destructive">
            <X className="size-3.5" aria-hidden /> Reject
          </ToggleGroupItem>
        </ToggleGroup>
      </Section>

      <Section title="Details">
        <div className="space-y-1.5">
          <FieldLabel htmlFor={titleId} hint={`${draft.title.length}/200`}>
            Title
          </FieldLabel>
          <Input id={titleId} value={draft.title} maxLength={200} onChange={(e) => store.update("title", e.target.value)} />
        </div>
        <div className="space-y-1.5">
          <FieldLabel htmlFor={descId}>Description</FieldLabel>
          <Textarea
            id={descId}
            value={draft.description}
            rows={3}
            onChange={(e) => store.update("description", e.target.value)}
            className="min-h-16 text-sm"
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <FieldLabel htmlFor={catId}>Category</FieldLabel>
            <Input
              id={catId}
              list={`${catId}-list`}
              value={draft.category}
              onChange={(e) => store.update("category", e.target.value)}
            />
            <datalist id={`${catId}-list`}>
              {CATEGORIES.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
          </div>
          <div className="space-y-1.5">
            <FieldLabel htmlFor={tagsId}>Hashtags</FieldLabel>
            <Input
              id={tagsId}
              value={tagsText ?? draft.hashtags.map((t) => `#${t.replace(/^#+/, "")}`).join(" ")}
              placeholder="#tag #another"
              onChange={(e) => setTagsText(e.target.value)}
              onBlur={commitTags}
              onKeyDown={(e) => e.key === "Enter" && commitTags()}
            />
          </div>
        </div>
      </Section>

      <CutsSection />

      <Section
        title="Why this clip"
        action={<Badge variant="outline" className="text-[10px]">{ORIGIN_LABELS[base.origin]}</Badge>}
      >
        {base.rationale ? <p className="text-sm leading-relaxed text-foreground/90">{base.rationale}</p> : null}
        {base.transcript_excerpt ? (
          <blockquote className="border-l-2 border-primary/50 pl-3 text-xs leading-relaxed text-muted-foreground italic">
            “{base.transcript_excerpt}”
          </blockquote>
        ) : null}
        {scored ? (
          <div className="space-y-3 pt-1">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">Overall</span>
              <ScoreBadge score={scores.overall} size="md" />
            </div>
            {(
              [
                ["Interest", scores.interest],
                ["Hook", scores.hook],
                ["Retention", scores.retention],
                ["Visual quality", scores.visual_quality],
                ...(scores.instruction_match !== null ? ([["Matches instructions", scores.instruction_match]] as const) : []),
              ] as Array<readonly [string, number]>
            ).map(([label, value]) => (
              <div key={label} className="space-y-1">
                <div className="flex justify-between text-[11px]">
                  <span className="text-muted-foreground">{label}</span>
                  <span className="font-medium text-foreground tabular-nums">{Math.round(value)}</span>
                </div>
                <ScoreMeter score={value} />
              </div>
            ))}
            <p className="flex gap-1.5 text-[11px] leading-relaxed text-muted-foreground">
              <Info className="mt-px size-3 shrink-0" aria-hidden />
              Heuristic estimates from the transcript, audio and visuals — not a prediction of views or virality.
            </p>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">Clips created by hand are not scored.</p>
        )}
      </Section>
    </div>
  );
}

/** Segments of the clip (source / original times), total duration and the silence-removal action. */
function CutsSection() {
  const { controller, source, project, transcript, ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const segs = draft.segments;
  const offsets = segmentOffsets(segs);
  const total = totalDuration(segs);
  const hasRanges = project.source_ranges.length > 0;
  const words = transcriptWords(transcript);
  const selectedId = ui.selection?.kind === "segment" ? ui.selection.id : null;

  const removeSilences = () => {
    const saved = actions.removeSilences(words);
    if (saved > 0) toast.success(`Removed ${saved.toFixed(1)} s of silence`, { description: "Undo with ⌘Z if you prefer the original cut." });
    else toast.info("No silences to remove", { description: `No pause of ${SILENCE_GAP_S} s or more between words.` });
  };

  return (
    <Section
      title="Cuts"
      description={
        <>
          {segs.length} segment{segs.length === 1 ? "" : "s"} · total{" "}
          <span className="text-foreground tabular-nums">{formatTimestamp(total, { decimals: 2, forceDecimals: true })}</span>. Source
          timestamps{hasRanges ? " (original video times below)" : ""}.
        </>
      }
      action={
        <Button variant="ghost" size="xs" onClick={() => ui.setFragmentOpen(true)}>
          <SquarePlus aria-hidden /> Add
        </Button>
      }
    >
      <ol className="space-y-1.5" aria-label="Segments">
        {segs.map((seg, i) => {
          const selected = seg.id === selectedId;
          const validateStart = (t: number) => (t < 0 ? "Must be ≥ 0:00" : seg.end - t < MIN_SEGMENT_S ? `At least ${MIN_SEGMENT_S}s long` : null);
          const validateEnd = (t: number) =>
            t > source.duration + 0.05 ? "After the end of the video" : t - seg.start < MIN_SEGMENT_S ? `At least ${MIN_SEGMENT_S}s long` : null;
          return (
            <li
              key={seg.id}
              className={cn("rounded-lg border p-2", selected ? "border-primary/60 bg-primary/[0.07]" : "border-border bg-surface-2/30")}
              onFocusCapture={() => ui.setSelection({ kind: "segment", id: seg.id })}
            >
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px]">
                <span className="flex h-5 min-w-5 items-center justify-center rounded bg-white/5 px-1 font-semibold tabular-nums">{i + 1}</span>
                <span className="text-muted-foreground tabular-nums">
                  at {formatTimestamp(offsets[i], { decimals: 1 })} · {(seg.end - seg.start).toFixed(2)} s long
                </span>
                {i > 0 && seg.transition_in.type !== "none" ? (
                  <Badge variant="outline" className="text-[10px]">
                    {TRANSITION_LABELS[seg.transition_in.type]}
                  </Badge>
                ) : null}
                <span className="ml-auto flex gap-0.5">
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    aria-label={`Go to segment ${i + 1}`}
                    onClick={() => {
                      controller.pause();
                      controller.seek(offsets[i]);
                      ui.setSelection({ kind: "segment", id: seg.id });
                    }}
                  >
                    <Locate aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    aria-label={`Delete segment ${i + 1}`}
                    disabled={segs.length <= 1}
                    onClick={() => actions.deleteSegment(seg.id)}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <TimeField
                  compact
                  label="Start"
                  value={seg.start}
                  validate={validateStart}
                  onCommit={(t) => actions.applySegments(trimSegment(segs, i, "start", t, source.duration))}
                />
                <TimeField
                  compact
                  label="End"
                  value={seg.end}
                  validate={validateEnd}
                  onCommit={(t) => actions.applySegments(trimSegment(segs, i, "end", t, source.duration))}
                />
              </div>
              {hasRanges ? (
                <p className="mt-1 text-[10px] text-muted-foreground tabular-nums">
                  Original {formatTimestamp(workToOriginal(seg.start, project.source_ranges), { decimals: 1 })} –{" "}
                  {formatTimestamp(workToOriginal(seg.end, project.source_ranges), { decimals: 1 })}
                </p>
              ) : null}
            </li>
          );
        })}
      </ol>
      <div className="space-y-1.5">
        <Button variant="outline" size="sm" className="w-full" onClick={removeSilences} disabled={words.length === 0}>
          <AudioWaveform aria-hidden /> Remove silences
        </Button>
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          {words.length === 0
            ? "Needs a transcript with word timing."
            : `Cuts every pause of ${SILENCE_GAP_S} s or more between transcribed words (keeps a little air around speech). The result is regular segments you can adjust.`}
        </p>
      </div>
    </Section>
  );
}
