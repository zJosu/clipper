"use client";

import {
  ArrowUpDown,
  Crosshair,
  Diamond,
  Hand,
  Info,
  Loader2,
  MessagesSquare,
  Plus,
  RotateCcw,
  Rows2,
  ScanFace,
  Shrink,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import type { ComponentType } from "react";

import { FillerPicker } from "@/components/fillers/filler-picker";
import { Button } from "@/components/ui/button";
import { REFRAME_METHOD_LABELS } from "@/lib/api/constants";
import { useSmartReframe } from "@/lib/api/hooks-v2";
import type { ReframeMethod } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { DEFAULT_SPLIT_BOTTOM, DEFAULT_SPLIT_TOP } from "@/lib/geometry";
import { totalDuration } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { Section, SliderField } from "./fields";

const METHODS: Array<{ id: ReframeMethod; icon: ComponentType<{ className?: string }>; description: string }> = [
  {
    id: "smart",
    icon: ScanFace,
    description: "A smoothed virtual camera follows faces and motion, frames conversations and cuts to whoever speaks.",
  },
  { id: "center", icon: Crosshair, description: "Static crop from the centre of the frame." },
  { id: "manual", icon: Hand, description: "You place the frame; keyframes move it over time." },
  { id: "fit", icon: Shrink, description: "Whole frame over a blurred copy of itself. Nothing is cropped." },
  { id: "split", icon: Rows2, description: "Two regions stacked, e.g. a facecam above the action." },
];

const pct = (v: number) => `${Math.round(v * 100)}%`;

/** What the smart camera follows (ReframePlan.source), in words. */
function trackingLabel(source: string | null | undefined): string | null {
  if (!source) return null;
  if (source.includes("speaker")) return "cuts to whoever is speaking";
  if (source.includes("group")) return "frames the conversation as a group";
  if (source.includes("two_shot")) return "keeps both people in frame";
  if (source.startsWith("faces")) return "follows faces";
  if (source.startsWith("motion")) return "follows motion";
  if (source.startsWith("saliency")) return "follows the most salient area";
  return null;
}

/** Recompute the Smart Crop of the clip now (faces, conversation, active speaker). Undoable like any edit. */
function RecomputeSmart() {
  const { store } = useEditor();
  const draft = useDraft();
  const smart = useSmartReframe({ silent: true });
  const run = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const plan = await smart.mutateAsync(store.clipId);
      store.update("reframe", { ...plan, zoom: draft.reframe.zoom }, { coalesce: "smart-reframe" });
      const what = trackingLabel(plan.source);
      toast.success("Smart camera updated", { description: what ? `It ${what}.` : undefined });
    } catch (err) {
      toast.error("Couldn't recompute the smart camera", { description: err instanceof Error ? err.message : String(err) });
    }
  };
  return (
    <Button variant="secondary" size="sm" className="w-full" onClick={() => void run()} disabled={smart.isPending}>
      {smart.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <MessagesSquare aria-hidden />}
      {smart.isPending ? "Analysing who speaks…" : "Recompute smart camera"}
    </Button>
  );
}

export function FramingTab() {
  const { controller, ui, store, project } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const plan = draft.reframe;
  const cropMethod = plan.method === "smart" || plan.method === "center" || plan.method === "manual";
  const clipDur = totalDuration(draft.segments);

  return (
    <div>
      <Section title="Reframing" description="How the horizontal source fills the vertical frame.">
        {/* ARIA radio pattern: one tab stop (the checked option), arrow keys move the selection */}
        <div
          className="grid gap-1.5"
          role="radiogroup"
          aria-label="Reframing method"
          onKeyDown={(e) => {
            const step =
              e.key === "ArrowDown" || e.key === "ArrowRight" ? 1 : e.key === "ArrowUp" || e.key === "ArrowLeft" ? -1 : 0;
            const edge = e.key === "Home" ? 0 : e.key === "End" ? METHODS.length - 1 : null;
            if (!step && edge === null) return;
            e.preventDefault();
            const current = Math.max(0, METHODS.findIndex((m) => m.id === plan.method));
            const next = edge ?? (current + step + METHODS.length) % METHODS.length;
            actions.setMethod(METHODS[next].id);
            e.currentTarget.querySelectorAll<HTMLButtonElement>("[role=radio]")[next]?.focus();
          }}
        >
          {METHODS.map(({ id, icon: Icon, description }) => {
            const active = plan.method === id;
            return (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={active}
                tabIndex={active ? 0 : -1}
                onClick={() => actions.setMethod(id)}
                className={cn(
                  "flex items-start gap-3 rounded-lg border px-3 py-2.5 text-left transition-all duration-150 outline-none focus-visible:ring-3 focus-visible:ring-ring/40",
                  active
                    ? "border-primary/60 bg-primary/10 shadow-[inset_0_0_0_1px_rgb(139_92_246/0.25)]"
                    : "border-border bg-surface-2/40 hover:border-white/15 hover:bg-surface-2",
                )}
              >
                <span
                  className={cn(
                    "mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md",
                    active ? "bg-primary-solid text-primary-foreground" : "bg-white/5 text-muted-foreground",
                  )}
                >
                  <Icon className="size-4" />
                </span>
                <span className="min-w-0">
                  <span className="block text-[13px] font-medium text-foreground">{REFRAME_METHOD_LABELS[id]}</span>
                  <span className="mt-0.5 block text-xs leading-snug text-muted-foreground">{description}</span>
                </span>
              </button>
            );
          })}
        </div>
        {plan.method === "smart" && plan.keyframes.length === 0 ? (
          <p className="flex gap-1.5 rounded-md border border-warning/25 bg-warning/8 px-2.5 py-2 text-[11px] leading-relaxed text-warning">
            <Info className="mt-px size-3 shrink-0" aria-hidden />
            No smart camera path is available for this clip yet, so it renders centred. Recompute it below.
          </p>
        ) : null}
        {plan.method === "smart" && plan.keyframes.length > 0 ? (
          <p className="text-[11px] text-muted-foreground">
            {plan.keyframes.length} camera keyframe{plan.keyframes.length === 1 ? "" : "s"}
            {trackingLabel(plan.source) ? ` · ${trackingLabel(plan.source)}` : ""}. Drag the frame to take over manually.
          </p>
        ) : null}
        {plan.method === "smart" ? <RecomputeSmart /> : null}
      </Section>

      {cropMethod ? (
        <Section title="Zoom" description="Tighter framing crops a smaller window of the source.">
          <SliderField
            label="Zoom"
            value={plan.zoom}
            min={1}
            max={3}
            step={0.05}
            format={(v) => `${v.toFixed(2)}×`}
            onChange={(v) => actions.patchReframe({ zoom: Math.round(v * 100) / 100 })}
          />
        </Section>
      ) : null}

      {plan.method === "manual" ? (
        <Section
          title="Keyframes"
          description="Drag the frame on the source or the preview. With two or more keyframes the frame moves linearly between them."
          action={
            <Button size="xs" variant="outline" onClick={actions.addKeyframeAtPlayhead}>
              <Plus aria-hidden /> Add at playhead
            </Button>
          }
        >
          <ul className="space-y-1">
            {plan.keyframes.map((k) => {
              const selected = ui.selectedKeyframe !== null && Math.abs(ui.selectedKeyframe - k.t) < 1e-6;
              const beyond = k.t > clipDur + 1e-6;
              return (
                <li
                  key={k.t}
                  className={cn(
                    "group flex items-center gap-2 rounded-md border px-2 py-1.5 transition-colors",
                    selected ? "border-primary/50 bg-primary/10" : "border-transparent hover:bg-white/[0.03]",
                  )}
                >
                  <Diamond className={cn("size-3 shrink-0", selected ? "fill-primary text-primary" : "text-muted-foreground")} aria-hidden />
                  <button
                    type="button"
                    className="font-mono text-xs text-foreground tabular-nums hover:text-primary"
                    onClick={() => {
                      controller.pause();
                      controller.seek(k.t);
                      ui.setSelectedKeyframe(k.t);
                    }}
                    title="Go to keyframe"
                  >
                    {formatTimestamp(k.t, { decimals: 2, forceDecimals: true })}
                  </button>
                  <span className="flex-1 text-[11px] text-muted-foreground tabular-nums">
                    x {pct(k.x)} · y {pct(k.y)}
                    {beyond ? " · after the end" : ""}
                  </span>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    aria-label={`Delete keyframe at ${formatTimestamp(k.t, { decimals: 2 })}`}
                    disabled={plan.keyframes.length <= 1}
                    onClick={() => actions.deleteKeyframe(k.t)}
                    className="opacity-60 group-hover:opacity-100"
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </li>
              );
            })}
          </ul>
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            For smooth motion keep keyframes at least half a second apart; one keyframe keeps the frame static. Moving
            the clip start keeps keyframes on the same source frames.
          </p>
        </Section>
      ) : null}

      {plan.method === "fit" ? (
        <Section title="Background" description="Blurred, slightly darkened copy of the video behind the full frame.">
          <SliderField
            label="Background blur"
            value={plan.background_blur}
            min={0}
            max={100}
            step={1}
            onChange={(v) => actions.patchReframe({ background_blur: Math.round(v) })}
          />
        </Section>
      ) : null}

      {plan.method === "split" ? (
        <Section
          title="Split layout"
          description="Drag the Top and Bottom regions on the source; the corner handle resizes them. Each panel shows the largest crop of its region."
          action={
            <>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label="Swap regions"
                title="Swap top and bottom"
                onClick={() => actions.patchReframe({ split_top: plan.split_bottom, split_bottom: plan.split_top })}
              >
                <ArrowUpDown aria-hidden />
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label="Reset regions"
                title="Reset to left / right halves"
                onClick={() => actions.patchReframe({ split_top: DEFAULT_SPLIT_TOP, split_bottom: DEFAULT_SPLIT_BOTTOM, split_ratio: 0.5 })}
              >
                <RotateCcw aria-hidden />
              </Button>
            </>
          }
        >
          <SliderField
            label="Top panel height"
            value={plan.split_ratio}
            min={0.2}
            max={0.8}
            step={0.01}
            format={pct}
            onChange={(v) => actions.patchReframe({ split_ratio: Math.round(v * 100) / 100 })}
          />
          <dl className="grid grid-cols-2 gap-2 text-[11px]">
            {(
              [
                ["Top", plan.split_top ?? DEFAULT_SPLIT_TOP],
                ["Bottom", plan.split_bottom ?? DEFAULT_SPLIT_BOTTOM],
              ] as const
            ).map(([label, r]) => (
              <div key={label} className="rounded-md border border-border bg-surface-2/40 px-2 py-1.5">
                <dt className="font-medium text-foreground">{label}</dt>
                <dd className="text-muted-foreground tabular-nums">
                  {pct(r.w)} × {pct(r.h)} at {pct(r.x)}, {pct(r.y)}
                </dd>
              </div>
            ))}
          </dl>
        </Section>
      ) : null}

      <Section
        title="Split screen"
        description="Stack a muted looping video with the clip, e.g. gameplay or a satisfying loop, to hold attention."
      >
        <FillerPicker
          value={draft.filler}
          onChange={(next) => store.update("filler", next, { coalesce: "filler" })}
          excludeProject={project.id}
          showOffset
        />
        {draft.filler ? (
          <p className="flex gap-1.5 text-[11px] leading-relaxed text-muted-foreground">
            <Info className="mt-px size-3 shrink-0" aria-hidden />
            The reframing fills the clip panel and the captions sit on the seam between the two videos.
          </p>
        ) : null}
      </Section>
    </div>
  );
}
