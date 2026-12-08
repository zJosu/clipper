"use client";

import { Check, CornerDownLeft, CornerDownRight, Info, X } from "lucide-react";
import { useId, useState } from "react";

import { ScoreBadge, ScoreMeter, StatusBadge } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { ClipStatus } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";

import { useDraft, useDraftState, useEditor } from "../editor-context";
import { MIN_CLIP_S } from "../editor-utils";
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
  const { store, controller, source } = useEditor();
  const { base } = useDraftState();
  const draft = useDraft();
  const actions = useEditorActions();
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

  const validateStart = (t: number) =>
    t < 0 ? "Must be ≥ 0:00" : draft.end - t < MIN_CLIP_S ? `At least ${MIN_CLIP_S}s before the end` : null;
  const validateEnd = (t: number) =>
    t > source.duration + 0.05
      ? "After the end of the video"
      : t - draft.start < MIN_CLIP_S
        ? `At least ${MIN_CLIP_S}s after the start`
        : null;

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

      <Section
        title="Timing"
        description={`Source timestamps. Duration ${formatTimestamp(draft.end - draft.start, { decimals: 2, forceDecimals: true })}.`}
      >
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <TimeField label="Start" value={draft.start} validate={validateStart} onCommit={(t) => actions.setRange(t, draft.end)} />
            <Button
              variant="ghost"
              size="xs"
              className="w-full text-muted-foreground"
              onClick={() => {
                const t = controller.time;
                if (!validateStart(t)) actions.setRange(t, draft.end);
              }}
            >
              <CornerDownRight aria-hidden /> Set at playhead
            </Button>
          </div>
          <div className="space-y-1.5">
            <TimeField label="End" value={draft.end} validate={validateEnd} onCommit={(t) => actions.setRange(draft.start, t)} />
            <Button
              variant="ghost"
              size="xs"
              className="w-full text-muted-foreground"
              onClick={() => {
                const t = controller.time;
                if (!validateEnd(t)) actions.setRange(draft.start, t);
              }}
            >
              <CornerDownLeft aria-hidden /> Set at playhead
            </Button>
          </div>
        </div>
      </Section>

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
