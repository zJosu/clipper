"use client";

import { AlignCenter, AlignLeft, AlignRight, Loader2, Locate, Megaphone, Sparkles, Trash2, Type, Zap } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useSuggestHook } from "@/lib/api/hooks-v2";
import type { OverlayAnimation, OverlayPresetId, OverlayStyle, TextOverlay } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { cssFontStack, familyWeights, resolveFontFace, subtitleFontFamilies } from "@/lib/subtitle-render";
import { totalDuration } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { MIN_ITEM_S } from "../composition";
import { useDraft, useEditor } from "../editor-context";
import { OVERLAY_PRESET_IDS, OVERLAY_PRESET_LABELS, overlayPreset, parseAccents, plainText } from "../overlay-presets";
import { useEditorActions } from "../use-editor-actions";
import { ColorField, FieldLabel, Section, SliderField, SwitchRow, TimeField } from "./fields";

const ANIMATIONS: Array<{ id: OverlayAnimation; label: string }> = [
  { id: "none", label: "None" },
  { id: "pop", label: "Pop" },
  { id: "fade", label: "Fade" },
  { id: "slide_up", label: "Slide up" },
  { id: "typewriter", label: "Typewriter" },
];

const KIND_LABEL: Record<TextOverlay["kind"], string> = { hook: "Hook", text: "Text", cta: "CTA" };

/** Inspector "Text": on-screen texts (hook / text / call to action), AI hook, presets and full styling. */
export function TextTab() {
  const { ui, controller } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const overlays = draft.overlays;
  const selected = ui.selection?.kind === "overlay" ? overlays.find((o) => o.id === ui.selection?.id) : undefined;

  return (
    <div>
      <Section title="On-screen text" description="Hooks, labels and calls to action burned into the video.">
        <div className="grid grid-cols-3 gap-1.5">
          <Button variant="outline" size="sm" onClick={() => actions.addOverlay("hook")}>
            <Zap aria-hidden /> Hook
          </Button>
          <Button variant="outline" size="sm" onClick={() => actions.addOverlay("text")}>
            <Type aria-hidden /> Text
          </Button>
          <Button variant="outline" size="sm" onClick={() => actions.addOverlay("cta")}>
            <Megaphone aria-hidden /> CTA
          </Button>
        </div>
        {overlays.length === 0 ? (
          <p className="text-xs text-muted-foreground">No texts yet. Hooks start at 0:00; texts and CTAs are added at the playhead.</p>
        ) : (
          <ul className="space-y-1" aria-label="Texts">
            {overlays.map((o) => {
              const sel = o.id === selected?.id;
              return (
                <li key={o.id}>
                  <button
                    type="button"
                    aria-pressed={sel}
                    onClick={() => {
                      ui.setSelection({ kind: "overlay", id: o.id });
                      controller.pause();
                      if (controller.time < o.start || controller.time >= o.end) controller.seek(o.start);
                    }}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md border px-2 py-1.5 text-left text-xs transition-colors",
                      sel ? "border-primary/60 bg-primary/[0.08]" : "border-border hover:bg-white/[0.03]",
                    )}
                  >
                    <Badge variant="outline" className="shrink-0 text-[10px]">
                      {KIND_LABEL[o.kind]}
                    </Badge>
                    {o.origin === "ai" ? <Sparkles className="size-3 shrink-0 text-primary" aria-label="AI" /> : null}
                    <span className="min-w-0 flex-1 truncate">{plainText(o.text)}</span>
                    <span className="shrink-0 font-mono text-[10px] text-muted-foreground tabular-nums">
                      {formatTimestamp(o.start, { decimals: 1 })}–{formatTimestamp(o.end, { decimals: 1 })}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </Section>
      <AiHookSection />
      {selected ? <OverlayEditor key={selected.id} overlay={selected} /> : null}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ AI hook
function AiHookSection() {
  const { store, ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const suggest = useSuggestHook({ silent: true });
  const [options, setOptions] = useState<string[]>([]);
  const hook = draft.overlays.find((o) => o.kind === "hook");
  const aiHook = draft.overlays.find((o) => o.kind === "hook" && o.origin === "ai");

  const run = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const res = await suggest.mutateAsync(store.clipId);
      setOptions([res.text, ...res.alternatives.filter((a) => a && a !== res.text)]);
    } catch (err) {
      toast.error("Couldn't suggest a hook", { description: err instanceof Error ? err.message : String(err) });
    }
  };

  const use = (text: string) => {
    if (hook) {
      actions.updateOverlay(hook.id, { text, origin: "ai" });
      ui.setSelection({ kind: "overlay", id: hook.id });
    } else {
      actions.addOverlay("hook", { text, origin: "ai" });
    }
    store.breakCoalescing();
  };

  return (
    <Section
      title="AI hook"
      description="A short opening line (≤ 8 words) written by the local language model from the clip's transcript."
      action={aiHook ? (
        <Button variant="ghost" size="xs" className="text-muted-foreground" onClick={() => actions.removeOverlay(aiHook.id)}>
          <Trash2 aria-hidden /> Remove AI hook
        </Button>
      ) : null}
    >
      <Button variant="secondary" size="sm" className="w-full" onClick={() => void run()} disabled={suggest.isPending}>
        {suggest.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Sparkles aria-hidden />}
        {suggest.isPending ? "Writing a hook…" : "Generate hook with AI"}
      </Button>
      {suggest.isPending ? (
        <p className="text-[11px] text-muted-foreground" role="status">
          The local model is reading the transcript; this can take a few seconds.
        </p>
      ) : null}
      {options.length > 0 ? (
        <ul className="space-y-1" aria-label="Hook suggestions">
          {options.map((t, i) => (
            <li key={`${i}-${t}`} className="flex items-center gap-2 rounded-md border border-border px-2 py-1.5 text-xs">
              <span className="min-w-0 flex-1">{t}</span>
              <Button size="xs" variant={i === 0 ? "default" : "outline"} onClick={() => use(t)}>
                {hook ? "Use" : "Add"}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </Section>
  );
}

// ------------------------------------------------------------------------------------------------ editor
function OverlayEditor({ overlay: o }: { overlay: TextOverlay }) {
  const { fonts, ui, store } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const total = totalDuration(draft.segments);
  const textId = useId();
  const textRef = useRef<HTMLTextAreaElement>(null);
  const st = o.style;
  const set = (patch: Partial<OverlayStyle>) => actions.patchOverlayStyle(o.id, patch);
  const families = useMemo(() => {
    const list = subtitleFontFamilies(fonts);
    return list.includes(st.font_family) ? list : [st.font_family, ...list];
  }, [fonts, st.font_family]);
  const weights = useMemo(() => {
    const w = familyWeights(st.font_family, fonts);
    return w.length ? w : [st.font_weight];
  }, [fonts, st.font_family, st.font_weight]);

  // double-click on the preview / timeline → focus the text field
  useEffect(() => {
    if (ui.editingOverlayId === o.id && ui.tab === "text") {
      textRef.current?.focus();
      textRef.current?.select();
    }
  }, [ui.editingOverlayId, ui.tab, o.id]);

  const runs = parseAccents(o.text);

  return (
    <>
      <Section
        title={`${KIND_LABEL[o.kind]} text`}
        action={
          <Button variant="ghost" size="xs" className="text-muted-foreground" onClick={() => actions.removeOverlay(o.id)}>
            <Trash2 aria-hidden /> Delete
          </Button>
        }
      >
        <div className="space-y-1.5">
          <FieldLabel htmlFor={textId} hint={`${o.text.length}/300`}>
            Text
          </FieldLabel>
          <Textarea
            ref={textRef}
            id={textId}
            value={o.text}
            rows={2}
            maxLength={300}
            onChange={(e) => {
              const v = e.target.value;
              if (v.trim()) actions.updateOverlay(o.id, { text: v });
            }}
            onBlur={() => {
              store.breakCoalescing();
              if (ui.editingOverlayId === o.id) ui.setEditingOverlayId(null);
            }}
            className="min-h-14 text-sm"
          />
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            Wrap words in <code className="rounded bg-white/10 px-1">*asterisks*</code> to colour them with the accent colour
            {runs.some((r) => r.accent) ? (
              <>
                {" "}
                — preview:{" "}
                {runs.map((r, i) => (
                  <span key={i} style={r.accent ? { color: st.accent_color, fontWeight: 700 } : undefined}>
                    {r.text}
                  </span>
                ))}
              </>
            ) : (
              "."
            )}
          </p>
        </div>
        <div className="space-y-1.5">
          <FieldLabel>Kind</FieldLabel>
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={o.kind}
            onValueChange={(v) => v && actions.updateOverlay(o.id, { kind: v as TextOverlay["kind"] })}
            className="w-full"
            aria-label="Text kind"
          >
            <ToggleGroupItem value="hook" className="flex-1 text-xs">
              Hook
            </ToggleGroupItem>
            <ToggleGroupItem value="text" className="flex-1 text-xs">
              Text
            </ToggleGroupItem>
            <ToggleGroupItem value="cta" className="flex-1 text-xs">
              CTA
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
      </Section>

      <Section title="Preset">
        <div className="grid grid-cols-3 gap-1.5">
          {OVERLAY_PRESET_IDS.map((id: OverlayPresetId) => {
            const p = overlayPreset(id);
            const active = st.preset === id;
            return (
              <button
                key={id}
                type="button"
                aria-pressed={active}
                onClick={() => actions.updateOverlay(o.id, { style: { ...p } })}
                className={cn(
                  "flex h-14 flex-col items-center justify-center gap-1 overflow-hidden rounded-md border bg-[radial-gradient(circle_at_30%_20%,#3f3f46,#18181b_60%,#09090b)] px-1 text-[10px] outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  active ? "border-primary ring-1 ring-primary/40" : "border-border hover:border-white/20",
                )}
              >
                <PresetSample style={p} fonts={fonts} />
                <span className="text-muted-foreground">{OVERLAY_PRESET_LABELS[id]}</span>
              </button>
            );
          })}
        </div>
      </Section>

      <Section title="Font">
        <div className="grid grid-cols-[1fr_auto] gap-2">
          <div className="space-y-1.5">
            <FieldLabel>Family</FieldLabel>
            <Select
              value={st.font_family}
              onValueChange={(family) => set({ font_family: family, font_weight: resolveFontFace(family, st.font_weight, fonts).weight })}
            >
              <SelectTrigger className="w-full" aria-label="Font family">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {families.map((f) => (
                  <SelectItem key={f} value={f}>
                    {f}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <FieldLabel>Weight</FieldLabel>
            <Select value={String(st.font_weight)} onValueChange={(v) => set({ font_weight: Number(v) })}>
              <SelectTrigger className="w-24" aria-label="Font weight">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {weights.map((w) => (
                  <SelectItem key={w} value={String(w)}>
                    {w}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
        <SliderField label="Size" value={st.font_size} min={16} max={220} onChange={(v) => set({ font_size: v })} format={(v) => `${v}px`} description="At 1080 px width. You can also drag the corner handle on the preview." />
        <SwitchRow label="Uppercase" checked={st.uppercase} onCheckedChange={(v) => set({ uppercase: v })} />
        <div className="space-y-1.5">
          <FieldLabel>Alignment</FieldLabel>
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={st.align}
            onValueChange={(v) => v && set({ align: v as OverlayStyle["align"] })}
            aria-label="Text alignment"
          >
            <ToggleGroupItem value="left" aria-label="Align left">
              <AlignLeft aria-hidden />
            </ToggleGroupItem>
            <ToggleGroupItem value="center" aria-label="Align center">
              <AlignCenter aria-hidden />
            </ToggleGroupItem>
            <ToggleGroupItem value="right" aria-label="Align right">
              <AlignRight aria-hidden />
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
        <SliderField label="Max width" value={Math.round(st.max_width * 100)} min={30} max={100} onChange={(v) => set({ max_width: v / 100 })} format={(v) => `${v}%`} />
      </Section>

      <Section title="Colours">
        <div className="grid grid-cols-2 gap-3">
          <ColorField label="Text" value={st.text_color} onChange={(v) => set({ text_color: v })} />
          <ColorField label="Accent" value={st.accent_color} onChange={(v) => set({ accent_color: v })} />
        </div>
        <SwitchRow
          label="Background box"
          checked={!!st.box_color}
          onCheckedChange={(v) => set({ box_color: v ? (st.box_color ?? "#000000") : null })}
        />
        {st.box_color ? (
          <div className="grid grid-cols-2 gap-3">
            <ColorField label="Box" value={st.box_color} onChange={(v) => set({ box_color: v })} />
            <SliderField label="Box opacity" value={Math.round(st.box_opacity * 100)} min={0} max={100} onChange={(v) => set({ box_opacity: v / 100 })} format={(v) => `${v}%`} />
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-3">
            <ColorField label="Outline" value={st.outline_color} onChange={(v) => set({ outline_color: v })} />
            <SliderField label="Outline width" value={st.outline_width} min={0} max={20} step={0.5} onChange={(v) => set({ outline_width: v })} format={(v) => `${v}px`} />
          </div>
        )}
        <SliderField label="Shadow" value={st.shadow_depth} min={0} max={20} step={0.5} onChange={(v) => set({ shadow_depth: v })} format={(v) => `${v}px`} />
      </Section>

      <Section title="Animation & timing">
        <div className="space-y-1.5">
          <FieldLabel>Animation</FieldLabel>
          <Select value={o.animation} onValueChange={(v) => actions.updateOverlay(o.id, { animation: v as OverlayAnimation })}>
            <SelectTrigger className="w-full" aria-label="Animation">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ANIMATIONS.map((a) => (
                <SelectItem key={a.id} value={a.id}>
                  {a.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <TimeField
            label="Start"
            value={o.start}
            validate={(t) => (t < 0 ? "Must be ≥ 0:00" : o.end - t < MIN_ITEM_S ? "Must be before the end" : null)}
            onCommit={(t) => actions.updateOverlay(o.id, { start: t })}
          />
          <TimeField
            label="End"
            value={o.end}
            validate={(t) => (t > total + 1e-6 ? "After the end of the clip" : t - o.start < MIN_ITEM_S ? "Must be after the start" : null)}
            onCommit={(t) => actions.updateOverlay(o.id, { end: t })}
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <SliderField label="Horizontal" value={Math.round(o.x * 100)} min={0} max={100} onChange={(v) => actions.updateOverlay(o.id, { x: v / 100 })} format={(v) => `${v}%`} />
          <SliderField label="Vertical" value={Math.round(o.y * 100)} min={0} max={100} onChange={(v) => actions.updateOverlay(o.id, { y: v / 100 })} format={(v) => `${v}%`} />
        </div>
        <Button
          variant="ghost"
          size="xs"
          className="text-muted-foreground"
          onClick={() => actions.updateOverlay(o.id, { x: 0.5 })}
        >
          <Locate aria-hidden /> Center horizontally
        </Button>
      </Section>
    </>
  );
}

function PresetSample({ style, fonts }: { style: OverlayStyle; fonts: ReturnType<typeof useEditor>["fonts"] }) {
  const w = resolveFontFace(style.font_family, style.font_weight, fonts).weight;
  return (
    <span
      className="truncate px-1 text-[11px] leading-tight"
      style={{
        fontFamily: cssFontStack(style.font_family),
        fontWeight: w,
        color: style.text_color,
        background: style.box_color ?? undefined,
        WebkitTextStroke: !style.box_color && style.outline_width > 0 ? `1px ${style.outline_color}` : undefined,
        paintOrder: "stroke fill",
        textTransform: style.uppercase ? "uppercase" : undefined,
      }}
    >
      Big <span style={{ color: style.accent_color }}>idea</span>
    </span>
  );
}
