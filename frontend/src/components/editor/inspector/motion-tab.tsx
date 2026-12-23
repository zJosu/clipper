"use client";

import { AlertTriangle, Loader2, Locate, Plus, Sparkles, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useCapabilities } from "@/lib/api/hooks";
import { useSuggestMotion } from "@/lib/api/hooks-v2";
import type { MotionKeyword, MotionSpec, MotionStyle } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { DEFAULT_MOTION, MOTION_KEYWORD_DEFAULT_S, MOTION_MAX_KEYWORDS, MOTION_STYLES } from "@/lib/motion";
import { totalDuration } from "@/lib/timeline";

import { newId } from "../composition";
import { useDraft, useEditor } from "../editor-context";
import { ColorField, FieldLabel, Section, SliderField, SwitchRow, TimeField } from "./fields";

const ACCENTS = ["#FFD60A", "#FF3366", "#00E5FF", "#7CFF4F", "#FFFFFF"];

/** Inspector "Viral": the motion graphics layer (AI keywords with emoji, progress bar, end call to action). */
export function MotionTab() {
  const { store, controller } = useEditor();
  const draft = useDraft();
  const caps = useCapabilities();
  const motion = draft.motion;
  const on = !!motion?.enabled;
  const total = totalDuration(draft.segments);
  const unavailable = caps.data?.motion && !caps.data.motion.installed ? caps.data.motion.detail : null;

  const set = (patch: Partial<MotionSpec>, coalesce = "motion") =>
    store.update("motion", { ...(motion ?? DEFAULT_MOTION), ...patch }, { coalesce });
  const setKeyword = (id: string, patch: Partial<MotionKeyword>) =>
    set({ keywords: (motion?.keywords ?? []).map((k) => (k.id === id ? { ...k, ...patch, origin: "user" } : k)) }, `motion-kw-${id}`);

  const addAtPlayhead = () => {
    const keywords = motion?.keywords ?? [];
    if (keywords.length >= MOTION_MAX_KEYWORDS) return;
    const t = Math.max(0, Math.min(controller.time, total - MOTION_KEYWORD_DEFAULT_S));
    const kw: MotionKeyword = {
      id: newId("kw-", keywords),
      t: Math.round(t * 100) / 100,
      duration: MOTION_KEYWORD_DEFAULT_S,
      text: "WOW",
      emoji: "🔥",
      origin: "user",
    };
    set({ enabled: true, keywords: [...keywords, kw].sort((a, b) => a.t - b.t) }, "motion-add");
  };

  return (
    <div>
      <Section
        title="Motion graphics"
        description="Key words pop on screen with an emoji while they are said, a progress bar fills over the clip and a call to action closes it. Rendered with HyperFrames on top of the captions."
      >
        <SwitchRow
          label="Show motion graphics"
          checked={on}
          onCheckedChange={(v) => set({ enabled: v }, "motion-enabled")}
        />
        {unavailable ? (
          <p className="flex gap-1.5 rounded-md border border-warning/40 bg-warning/[0.06] px-2 py-1.5 text-[11px] leading-relaxed text-foreground">
            <AlertTriangle className="mt-px size-3 shrink-0 text-warning" aria-hidden />
            {unavailable}
          </p>
        ) : null}
        <AiMotionButton />
      </Section>

      {motion && on ? (
        <>
          <Section title="Look">
            <div className="space-y-1.5">
              <FieldLabel>Style</FieldLabel>
              <ToggleGroup
                type="single"
                variant="outline"
                size="sm"
                value={motion.style}
                onValueChange={(v) => v && set({ style: v as MotionStyle }, "motion-style")}
                className="w-full"
                aria-label="Motion style"
              >
                {MOTION_STYLES.map((s) => (
                  <ToggleGroupItem key={s.id} value={s.id} title={s.hint} className="flex-1 text-xs">
                    {s.label}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </div>
            <ColorField label="Accent colour" value={motion.accent} onChange={(c) => set({ accent: c }, "motion-accent")} />
            <div className="flex gap-1.5" role="group" aria-label="Accent presets">
              {ACCENTS.map((c) => (
                <button
                  key={c}
                  type="button"
                  aria-label={`Accent ${c}`}
                  aria-pressed={motion.accent.toUpperCase() === c}
                  onClick={() => set({ accent: c }, "motion-accent")}
                  className="size-6 rounded-md ring-1 ring-black/15 transition-transform hover:scale-110 aria-pressed:ring-2 aria-pressed:ring-primary"
                  style={{ backgroundColor: c }}
                />
              ))}
            </div>
            <SwitchRow
              label="Progress bar"
              description="A thin bar at the top that fills until the end: viewers stay to see it finish."
              checked={motion.progress_bar}
              onCheckedChange={(v) => set({ progress_bar: v }, "motion-bar")}
            />
          </Section>

          <Section
            title="Keywords"
            description="Short (1–3 words), at the moment they are said. Keep them a few seconds apart."
            action={
              <Button size="xs" variant="outline" onClick={addAtPlayhead} disabled={motion.keywords.length >= MOTION_MAX_KEYWORDS}>
                <Plus aria-hidden /> At playhead
              </Button>
            }
          >
            {motion.keywords.length === 0 ? (
              <p className="text-xs text-muted-foreground">No keywords. Generate them with AI or add one at the playhead.</p>
            ) : (
              <ul className="space-y-2" aria-label="Keywords">
                {motion.keywords.map((k) => (
                  <li key={k.id} className="space-y-1.5 rounded-md border border-border p-2">
                    <div className="flex items-center gap-1.5">
                      <Input
                        aria-label="Emoji"
                        value={k.emoji ?? ""}
                        maxLength={16}
                        onChange={(e) => setKeyword(k.id, { emoji: e.target.value.trim() || null })}
                        className="h-7 w-11 shrink-0 px-1 text-center text-sm"
                      />
                      <Input
                        aria-label="Keyword text"
                        value={k.text}
                        maxLength={28}
                        onChange={(e) => e.target.value.trim() && setKeyword(k.id, { text: e.target.value })}
                        className="h-7 min-w-0 flex-1 text-xs font-semibold"
                      />
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        aria-label="Go to this keyword"
                        onClick={() => {
                          controller.seek(k.t);
                          controller.play();
                        }}
                      >
                        <Locate aria-hidden />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        aria-label="Delete keyword"
                        onClick={() => set({ keywords: motion.keywords.filter((x) => x.id !== k.id) }, "motion-del")}
                      >
                        <Trash2 aria-hidden />
                      </Button>
                    </div>
                    <div className="flex items-center gap-2">
                      <TimeField
                        compact
                        value={k.t}
                        decimals={1}
                        validate={(t) => (t < 0 ? "Must be ≥ 0:00" : t >= total ? "After the end of the clip" : null)}
                        onCommit={(t) => setKeyword(k.id, { t })}
                        className="w-24"
                      />
                      <span className="text-[11px] text-muted-foreground tabular-nums">for {k.duration.toFixed(1)} s</span>
                      {k.origin === "ai" ? (
                        <Badge variant="outline" className="ml-auto gap-1 text-[10px]">
                          <Sparkles className="size-2.5" aria-hidden /> AI
                        </Badge>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          <Section title="Call to action" description="Shown over the last seconds of the clip, e.g. “Follow for part 2”.">
            <Input
              aria-label="Call to action"
              placeholder="No call to action"
              value={motion.cta ?? ""}
              maxLength={48}
              onChange={(e) => set({ cta: e.target.value || null }, "motion-cta")}
              className="h-8 text-xs"
            />
            {motion.cta?.trim() ? (
              <SliderField
                label="Shown for"
                value={motion.cta_duration}
                min={1.5}
                max={5}
                step={0.1}
                onChange={(v) => set({ cta_duration: Math.round(v * 10) / 10 }, "motion-cta-d")}
                format={(v) => `${v.toFixed(1)} s`}
              />
            ) : null}
            <p className="text-[11px] text-muted-foreground">
              Ends at {formatTimestamp(total, { decimals: 1 })}. The hook title stays on top during its own time.
            </p>
          </Section>
        </>
      ) : null}
    </div>
  );
}

function AiMotionButton() {
  const { store } = useEditor();
  const suggest = useSuggestMotion({ silent: true });

  const run = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const next = await suggest.mutateAsync(store.clipId);
      store.update("motion", next, { coalesce: "motion-ai" });
      const n = next.keywords.length;
      toast.success(`${n} keyword${n === 1 ? "" : "s"} placed`, {
        description: next.cta ? `Call to action: “${next.cta}”` : undefined,
      });
    } catch (err) {
      toast.error("Couldn't design the motion graphics", { description: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <Button variant="secondary" size="sm" className="w-full" onClick={() => void run()} disabled={suggest.isPending}>
      {suggest.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Sparkles aria-hidden />}
      {suggest.isPending ? "Choosing the key moments…" : "Generate with AI"}
    </Button>
  );
}
