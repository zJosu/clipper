"use client";

import { Info } from "lucide-react";
import { useMemo } from "react";

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { DEFAULT_SUBTITLE_STYLE, SUBTITLE_PRESET_IDS, SUBTITLE_PRESET_LABELS } from "@/lib/api/constants";
import type { FontInfo, HighlightMode, SubtitlePresetId, SubtitleStyle } from "@/lib/api/types";
import { outputSize } from "@/lib/geometry";
import {
  familyWeights,
  fontFaceFamily,
  libassEmScale,
  resolveFontFace,
  SAFE_BOTTOM,
  SAFE_TOP,
  subtitleCss,
  subtitleFontFamilies,
  subtitleMetrics,
} from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { ColorField, FieldLabel, Section, SliderField, SwitchRow } from "./fields";
import { TemplateSection } from "./template-section";

const WEIGHT_NAMES: Record<number, string> = {
  100: "Thin",
  200: "ExtraLight",
  300: "Light",
  400: "Regular",
  500: "Medium",
  600: "SemiBold",
  700: "Bold",
  800: "ExtraBold",
  900: "Black",
};

const STYLE_KEYS = Object.keys(DEFAULT_SUBTITLE_STYLE).filter((k) => k !== "preset") as Array<keyof SubtitleStyle>;

function matchesPreset(style: SubtitleStyle, preset: SubtitleStyle | undefined): boolean {
  if (!preset) return false;
  return STYLE_KEYS.every((k) => style[k] === preset[k]);
}

/** Mini preview of a style: two words, the second one highlighted, at a readable size. */
function StyleSample({ style, fonts, text = "Make it pop" }: { style: SubtitleStyle; fonts: FontInfo[]; text?: string }) {
  const css = useMemo(() => {
    // scale the 1080-wide metrics so the sample renders at ~15 px
    const target = 15;
    const frameW = (1080 * target) / Math.max(1, style.font_size * libassEmScale(style.font_family));
    const m = subtitleMetrics(style, null, 1080, 1920, frameW, (frameW * 16) / 9);
    return subtitleCss(style, m, resolveFontFace(style.font_family, style.font_weight, fonts).weight);
  }, [style, fonts]);
  const words = (style.uppercase ? text.toUpperCase() : text).split(" ");
  return (
    <span style={{ ...css.text, lineHeight: 1.25 }} className="whitespace-nowrap">
      {words.map((w, i) => (
        <span key={i}>
          {i > 0 ? " " : null}
          <span style={i === 1 && style.highlight_mode !== "none" ? css.activeWord : undefined}>{w}</span>
        </span>
      ))}
    </span>
  );
}

export function StyleTab() {
  const { presets, fonts, store, ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const style = draft.subtitle_style;
  const families = useMemo(() => {
    const list = subtitleFontFamilies(fonts);
    return list.includes(style.font_family) ? list : [style.font_family, ...list];
  }, [fonts, style.font_family]);
  const weights = useMemo(() => {
    const w = familyWeights(style.font_family, fonts);
    return w.length ? w : [style.font_weight];
  }, [fonts, style.font_family, style.font_weight]);
  const resolved = resolveFontFace(style.font_family, style.font_weight, fonts);
  const presetStyle = presets?.[style.preset];
  const custom = presets ? !matchesPreset(style, presetStyle) : false;
  const out = outputSize(draft.export_settings.aspect_ratio, draft.export_settings.resolution);
  const metrics = subtitleMetrics(style, draft.subtitle_track, out.w, out.h, out.w, out.h);
  const effectiveY = metrics.centerY / out.h;
  const clamped = Math.abs(effectiveY - style.position_y) > 0.005;
  const edited = draft.subtitle_track?.edited ?? false;

  const set = (patch: Partial<SubtitleStyle>) => actions.patchStyle(patch);

  return (
    <div>
      <TemplateSection />
      <Section
        title="Presets"
        description={custom ? `Customised from ${SUBTITLE_PRESET_LABELS[style.preset]}.` : "Start from a look, then fine-tune it."}
      >
        <div className="grid grid-cols-2 gap-2">
          {SUBTITLE_PRESET_IDS.map((id: SubtitlePresetId) => {
            const p = presets?.[id];
            const active = style.preset === id;
            return (
              <button
                key={id}
                type="button"
                disabled={!p}
                aria-pressed={active}
                onClick={() => p && store.update("subtitle_style", { ...p, preset: id })}
                className={cn(
                  "group flex flex-col overflow-hidden rounded-lg border text-left transition-all duration-150 outline-none focus-visible:ring-3 focus-visible:ring-ring/40 disabled:opacity-50",
                  active ? "border-primary ring-1 ring-primary/40" : "border-border hover:border-white/20",
                )}
              >
                <span className="flex h-16 items-center justify-center overflow-hidden bg-[radial-gradient(circle_at_30%_20%,#3f3f46,#18181b_60%,#09090b)] px-2">
                  {p ? <StyleSample style={p} fonts={fonts} /> : <span className="h-3 w-16 animate-pulse rounded bg-white/10" />}
                </span>
                <span className="flex items-center justify-between px-2 py-1.5 text-[11px] font-medium">
                  {SUBTITLE_PRESET_LABELS[id]}
                  {active && custom ? <span className="text-[10px] font-normal text-muted-foreground">custom</span> : null}
                </span>
              </button>
            );
          })}
        </div>
      </Section>

      <Section title="Text">
        <div className="grid grid-cols-[1fr_auto] gap-2">
          <div className="space-y-1.5">
            <FieldLabel>Font</FieldLabel>
            <Select
              value={style.font_family}
              onValueChange={(family) => {
                const r = resolveFontFace(family, style.font_weight, fonts);
                set({ font_family: family, font_weight: r.weight });
              }}
            >
              <SelectTrigger className="w-full" aria-label="Font family">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {families.map((f) => (
                  <SelectItem key={f} value={f}>
                    <span style={{ fontFamily: `"${fontFaceFamily(f)}"`, fontWeight: resolveFontFace(f, 700, fonts).weight }}>{f}</span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <FieldLabel>Weight</FieldLabel>
            <Select value={String(resolved.weight)} onValueChange={(v) => set({ font_weight: Number(v) })}>
              <SelectTrigger className="w-[124px]" aria-label="Font weight">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {weights.map((w) => (
                  <SelectItem key={w} value={String(w)}>
                    {WEIGHT_NAMES[w] ?? w} · {w}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
        {resolved.file ? (
          <p className="text-[11px] text-muted-foreground">
            Rendered with <span className="font-mono">{resolved.file}</span> in both the preview and the export.
          </p>
        ) : (
          <p className="text-[11px] text-warning">This font isn&apos;t bundled; the export falls back to a system font.</p>
        )}
        <SliderField
          label="Size"
          value={style.font_size}
          min={16}
          max={200}
          step={1}
          format={(v) => `${v}px @1080`}
          onChange={(v) => set({ font_size: Math.round(v) })}
        />
        <SwitchRow label="Uppercase" checked={style.uppercase} onCheckedChange={(v) => set({ uppercase: v })} />
        <div className="grid grid-cols-2 gap-3">
          <ColorField label="Text" value={style.text_color} onChange={(c) => set({ text_color: c })} />
          <ColorField label="Outline" value={style.outline_color} onChange={(c) => set({ outline_color: c })} />
        </div>
        <SliderField
          label="Outline width"
          value={style.outline_width}
          min={0}
          max={20}
          step={0.5}
          format={(v) => `${v}px`}
          disabled={!!style.box_color}
          description={style.box_color ? "Not used while the background box is on." : undefined}
          onChange={(v) => set({ outline_width: v })}
        />
        <div className="grid grid-cols-2 items-end gap-3">
          <ColorField label="Shadow" value={style.shadow_color} onChange={(c) => set({ shadow_color: c })} disabled={!!style.box_color} />
          <SliderField
            label="Shadow depth"
            value={style.shadow_depth}
            min={0}
            max={20}
            step={0.5}
            format={(v) => `${v}px`}
            disabled={!!style.box_color}
            onChange={(v) => set({ shadow_depth: v })}
          />
        </div>
      </Section>

      <Section title="Background box">
        <SwitchRow
          label="Box behind the text"
          description="Replaces outline and shadow, like a caption card."
          checked={!!style.box_color}
          onCheckedChange={(v) => set({ box_color: v ? (presets?.boxed?.box_color ?? "#111113") : null })}
        />
        {style.box_color ? (
          <div className="grid grid-cols-2 items-end gap-3">
            <ColorField label="Box colour" value={style.box_color} onChange={(c) => set({ box_color: c })} />
            <SliderField
              label="Opacity"
              value={style.box_opacity}
              min={0}
              max={1}
              step={0.05}
              format={(v) => `${Math.round(v * 100)}%`}
              onChange={(v) => set({ box_opacity: Math.round(v * 100) / 100 })}
            />
          </div>
        ) : null}
      </Section>

      <Section title="Active word" description="Highlights each word as it is spoken (needs word timing).">
        <ToggleGroup
          type="single"
          variant="outline"
          size="sm"
          value={style.highlight_mode}
          onValueChange={(v) => v && set({ highlight_mode: v as HighlightMode })}
          className="w-full"
          aria-label="Highlight mode"
        >
          <ToggleGroupItem value="none" className="flex-1 text-xs">
            None
          </ToggleGroupItem>
          <ToggleGroupItem value="color" className="flex-1 text-xs">
            Colour
          </ToggleGroupItem>
          <ToggleGroupItem value="box" className="flex-1 text-xs">
            Box
          </ToggleGroupItem>
        </ToggleGroup>
        {style.highlight_mode !== "none" ? (
          <ColorField label="Highlight colour" value={style.highlight_color} onChange={(c) => set({ highlight_color: c })} />
        ) : null}
      </Section>

      <Section title="Position" description="Vertical centre of the captions. Guides show the platform UI areas.">
        <SliderField
          label="Vertical position"
          value={style.position_y}
          min={0.05}
          max={0.95}
          step={0.01}
          format={(v) => `${Math.round(v * 100)}% from top`}
          onChange={(v) => {
            if (!ui.showSafeZones) ui.setShowSafeZones(true);
            set({ position_y: Math.round(v * 100) / 100 });
          }}
        />
        {clamped ? (
          <p className="flex gap-1.5 text-[11px] leading-relaxed text-warning">
            <Info className="mt-px size-3 shrink-0" aria-hidden />
            Kept inside the safe area at {Math.round(effectiveY * 100)}%: captions avoid the top {SAFE_TOP * 100}% and
            bottom {SAFE_BOTTOM * 100}%.
          </p>
        ) : null}
      </Section>

      <Section
        title="Grouping"
        description={
          edited
            ? "Captions were edited by hand, so these limits apply after “Regenerate from transcript”."
            : "Changes regroup the captions from the transcript."
        }
      >
        <SliderField
          label="Max words per caption"
          value={style.max_words_per_cue}
          min={1}
          max={12}
          step={1}
          onChange={(v) => set({ max_words_per_cue: Math.round(v) })}
        />
        <SliderField
          label="Max characters per line"
          value={style.max_chars_per_line}
          min={8}
          max={60}
          step={1}
          onChange={(v) => set({ max_chars_per_line: Math.round(v) })}
        />
      </Section>
    </div>
  );
}
