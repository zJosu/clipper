"use client";

import { Loader2, Save } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useMemo, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { PageContainer, PageHeader } from "@/components/common";
import { ColorField, SliderField, SwitchRow } from "@/components/editor/inspector/fields";
import { OVERLAY_PRESET_IDS, OVERLAY_PRESET_LABELS, overlayPreset } from "@/components/editor/overlay-presets";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { REFRAME_METHOD_LABELS, REFRAME_METHODS, SUBTITLE_PRESET_IDS, SUBTITLE_PRESET_LABELS } from "@/lib/api/constants";
import { useAssets, useCreateTemplate, useFonts, useSubtitlePresets, useUpdateTemplate } from "@/lib/api/hooks";
import type {
  BrandTemplateRead,
  HighlightMode,
  OverlayAnimation,
  OverlayPresetId,
  ReframeMethod,
  SubtitlePresetId,
  SubtitleStyle,
  TemplateWrite,
  TransitionType,
  WatermarkPosition,
} from "@/lib/api/types";
import { familyWeights, subtitleFontFamilies } from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

import { AssetField } from "./asset-field";
import {
  DEFAULT_BUMPER,
  DEFAULT_WATERMARK,
  HOOK_ANIMATIONS,
  newTemplate,
  toWrite,
  TRANSITION_OPTIONS,
  validateTemplate,
  WATERMARK_POSITIONS,
} from "./template-model";
import { TemplateFontFaces, TemplatePreview } from "./template-preview";

const KEEP_REFRAME = "__keep__";
const HIGHLIGHT_LABELS: Record<HighlightMode, string> = { none: "None", color: "Color", box: "Box" };

function Card({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <section className="space-y-4 rounded-xl border border-border bg-card p-4 sm:p-5">
      <div>
        <h2 className="text-sm font-semibold">{title}</h2>
        {description ? <p className="mt-0.5 text-xs text-muted-foreground">{description}</p> : null}
      </div>
      {children}
    </section>
  );
}

function SelectField<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled,
}: {
  label: string;
  value: T;
  options: ReadonlyArray<{ value: T; label: string }>;
  onChange: (v: T) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </Label>
      <Select value={value} onValueChange={(v) => onChange(v as T)} disabled={disabled}>
        <SelectTrigger id={id} className="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((o) => (
            <SelectItem key={o.value} value={o.value}>
              {o.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** Create (no `initial`) or edit a brand template, with a live 9:16 mock preview. */
export function TemplateEditor({ initial }: { initial?: BrandTemplateRead }) {
  const router = useRouter();
  const [draft, setDraft] = useState<TemplateWrite>(() => (initial ? toWrite(initial) : newTemplate()));
  const [saved, setSaved] = useState<string>(() => JSON.stringify(initial ? toWrite(initial) : null));
  const dirty = JSON.stringify(draft) !== saved;
  const create = useCreateTemplate({ silent: true });
  const update = useUpdateTemplate({ silent: true });
  const fontsQ = useFonts();
  const presetsQ = useSubtitlePresets();
  const assetsQ = useAssets();
  const fonts = useMemo(() => fontsQ.data ?? [], [fontsQ.data]);
  const families = useMemo(() => subtitleFontFamilies(fonts), [fonts]);
  const nameId = useId();
  const error = validateTemplate(draft);
  const pending = create.isPending || update.isPending;
  const saveError = create.error ?? update.error;

  const set = <K extends keyof TemplateWrite>(key: K, v: TemplateWrite[K]) => setDraft((d) => ({ ...d, [key]: v }));
  const setSub = (patch: Partial<SubtitleStyle>) => setDraft((d) => ({ ...d, subtitle_style: { ...d.subtitle_style, ...patch } }));
  const setHook = (patch: Partial<TemplateWrite["hook_style"]>) =>
    setDraft((d) => ({ ...d, hook_style: { ...d.hook_style, ...patch } }));

  const save = () => {
    if (error) return;
    const body = { ...draft, name: draft.name.trim() };
    if (initial) {
      update.mutate(
        { id: initial.id, body },
        {
          onSuccess: (t) => {
            setDraft(toWrite(t));
            setSaved(JSON.stringify(toWrite(t)));
            toast.success("Template saved");
          },
        },
      );
    } else {
      create.mutate(body, {
        onSuccess: (t) => {
          toast.success("Template created");
          router.replace(`/templates/${t.id}`);
        },
      });
    }
  };

  const fontOptions = (families.length ? families : [draft.subtitle_style.font_family]).map((f) => ({ value: f, label: f }));
  const subWeights = familyWeights(draft.subtitle_style.font_family, fonts);
  const hookFonts = (families.length ? families : [draft.hook_style.font_family]).map((f) => ({ value: f, label: f }));

  return (
    <PageContainer className="max-w-6xl">
      <TemplateFontFaces fonts={fonts} />
      <PageHeader
        back={{ href: "/templates", label: "Brand templates" }}
        title={initial ? draft.name || "Untitled template" : "New template"}
        description="Applied to new clips when selected in the generation settings, or to existing clips from Results."
        actions={
          <>
            <Button variant="ghost" onClick={() => router.push("/templates")} disabled={pending}>
              {dirty ? "Discard" : "Back"}
            </Button>
            <Button onClick={save} disabled={!!error || pending || (!!initial && !dirty)}>
              {pending ? <Loader2 className="animate-spin" aria-hidden /> : <Save aria-hidden />}
              {initial ? "Save changes" : "Create template"}
            </Button>
          </>
        }
      />
      {saveError ? (
        <p role="alert" className="mb-4 rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2 text-sm">
          {saveError.message}
        </p>
      ) : null}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_280px]">
        <div className="min-w-0 space-y-5">
          <Card title="General">
            <div className="space-y-1.5">
              <Label htmlFor={nameId} className="text-xs font-medium text-muted-foreground">
                Name
              </Label>
              <Input
                id={nameId}
                value={draft.name}
                maxLength={80}
                onChange={(e) => set("name", e.target.value)}
                aria-invalid={error ? true : undefined}
              />
              {error ? <p className="text-[11px] text-destructive">{error}</p> : null}
            </div>
            <SwitchRow
              label="Default template"
              description="Preselected for new projects (Settings → Default template)."
              checked={!!draft.is_default}
              onCheckedChange={(v) => set("is_default", v)}
            />
          </Card>

          <Card title="Subtitles" description="Style of the burned-in captions.">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <SelectField<SubtitlePresetId>
                label="Preset"
                value={draft.subtitle_style.preset}
                options={SUBTITLE_PRESET_IDS.map((p) => ({ value: p, label: SUBTITLE_PRESET_LABELS[p] }))}
                onChange={(p) => {
                  const preset = presetsQ.data?.[p];
                  setSub(preset ? { ...preset, preset: p } : { preset: p });
                }}
              />
              <SelectField
                label="Font"
                value={draft.subtitle_style.font_family}
                options={fontOptions}
                onChange={(f) => setSub({ font_family: f })}
              />
              {subWeights.length > 1 ? (
                <SelectField
                  label="Weight"
                  value={String(draft.subtitle_style.font_weight)}
                  options={subWeights.map((w) => ({ value: String(w), label: String(w) }))}
                  onChange={(w) => setSub({ font_weight: Number(w) })}
                />
              ) : null}
              <SelectField<HighlightMode>
                label="Word highlight"
                value={draft.subtitle_style.highlight_mode}
                options={(["none", "color", "box"] as const).map((m) => ({ value: m, label: HIGHLIGHT_LABELS[m] }))}
                onChange={(m) => setSub({ highlight_mode: m })}
              />
              <ColorField label="Text color" value={draft.subtitle_style.text_color} onChange={(c) => setSub({ text_color: c })} />
              <ColorField
                label="Highlight color"
                value={draft.subtitle_style.highlight_color}
                onChange={(c) => setSub({ highlight_color: c })}
                disabled={draft.subtitle_style.highlight_mode === "none"}
              />
              <ColorField label="Outline color" value={draft.subtitle_style.outline_color} onChange={(c) => setSub({ outline_color: c })} />
              <SliderField
                label="Outline"
                value={draft.subtitle_style.outline_width}
                min={0}
                max={20}
                step={0.5}
                onChange={(v) => setSub({ outline_width: v })}
              />
              <SliderField
                label="Size"
                value={draft.subtitle_style.font_size}
                min={16}
                max={200}
                onChange={(v) => setSub({ font_size: v })}
                format={(v) => `${v}px`}
              />
              <SliderField
                label="Vertical position"
                value={Math.round(draft.subtitle_style.position_y * 100)}
                min={5}
                max={95}
                onChange={(v) => setSub({ position_y: v / 100 })}
                format={(v) => `${v}%`}
              />
            </div>
            <SwitchRow label="Uppercase" checked={draft.subtitle_style.uppercase} onCheckedChange={(v) => setSub({ uppercase: v })} />
          </Card>

          <Card title="Hook text" description="Title shown at the start of each clip when automatic hook text is on.">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <SelectField<OverlayPresetId>
                label="Style preset"
                value={draft.hook_style.preset}
                options={OVERLAY_PRESET_IDS.map((p) => ({ value: p, label: OVERLAY_PRESET_LABELS[p] }))}
                onChange={(p) => set("hook_style", overlayPreset(p))}
              />
              <SelectField<OverlayAnimation>
                label="Animation"
                value={draft.hook_animation}
                options={HOOK_ANIMATIONS}
                onChange={(a) => set("hook_animation", a)}
              />
              <SelectField label="Font" value={draft.hook_style.font_family} options={hookFonts} onChange={(f) => setHook({ font_family: f })} />
              <SliderField
                label="Size"
                value={draft.hook_style.font_size}
                min={16}
                max={220}
                onChange={(v) => setHook({ font_size: v })}
                format={(v) => `${v}px`}
              />
              <ColorField label="Text color" value={draft.hook_style.text_color} onChange={(c) => setHook({ text_color: c })} />
              <ColorField label="Accent color (*words*)" value={draft.hook_style.accent_color} onChange={(c) => setHook({ accent_color: c })} />
              {draft.hook_style.box_color ? (
                <ColorField label="Box color" value={draft.hook_style.box_color} onChange={(c) => setHook({ box_color: c })} />
              ) : (
                <ColorField label="Outline color" value={draft.hook_style.outline_color} onChange={(c) => setHook({ outline_color: c })} />
              )}
              <SliderField
                label="Duration"
                value={draft.hook_duration}
                min={1}
                max={10}
                step={0.5}
                onChange={(v) => set("hook_duration", v)}
                format={(v) => `${v.toFixed(1)} s`}
              />
            </div>
            <SwitchRow label="Uppercase" checked={draft.hook_style.uppercase} onCheckedChange={(v) => setHook({ uppercase: v })} />
          </Card>

          <Card title="Framing & motion">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <SelectField<string>
                label="Reframe method"
                value={draft.reframe_method ?? KEEP_REFRAME}
                options={[
                  { value: KEEP_REFRAME, label: "Keep generation setting" },
                  ...REFRAME_METHODS.map((m) => ({ value: m, label: REFRAME_METHOD_LABELS[m] })),
                ]}
                onChange={(m) => set("reframe_method", m === KEEP_REFRAME ? null : (m as ReframeMethod))}
              />
              <SelectField<TransitionType>
                label="Default transition between cuts"
                value={draft.default_transition.type}
                options={TRANSITION_OPTIONS}
                onChange={(t) => set("default_transition", { ...draft.default_transition, type: t })}
              />
              {draft.default_transition.type !== "none" ? (
                <SliderField
                  label="Transition duration"
                  value={draft.default_transition.duration}
                  min={0.05}
                  max={1.5}
                  step={0.05}
                  onChange={(v) => set("default_transition", { ...draft.default_transition, duration: v })}
                  format={(v) => `${v.toFixed(2)} s`}
                />
              ) : null}
            </div>
            <SwitchRow
              label="Auto zoom"
              description="Suggest punch-in zooms on emphatic moments."
              checked={draft.auto_zoom}
              onCheckedChange={(v) => set("auto_zoom", v)}
            />
          </Card>

          <Card title="Watermark" description="PNG with transparency works best.">
            <AssetField
              label="Watermark"
              kinds={["image"]}
              value={draft.watermark?.asset_id ?? null}
              onChange={(id) => set("watermark", id ? { ...(draft.watermark ?? DEFAULT_WATERMARK(id)), asset_id: id } : null)}
            />
            {draft.watermark ? (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div className="space-y-1.5 sm:col-span-2">
                  <p className="text-xs font-medium text-muted-foreground" id="wm-pos">
                    Position
                  </p>
                  <div role="radiogroup" aria-labelledby="wm-pos" className="grid grid-cols-3 gap-1.5 sm:grid-cols-5">
                    {WATERMARK_POSITIONS.map((p) => {
                      const on = draft.watermark?.position === p.value;
                      return (
                        <button
                          key={p.value}
                          type="button"
                          role="radio"
                          aria-checked={on}
                          onClick={() =>
                            draft.watermark && set("watermark", { ...draft.watermark, position: p.value as WatermarkPosition })
                          }
                          className={cn(
                            "rounded-md border px-2 py-1.5 text-xs transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
                            on ? "border-primary/60 bg-primary/10 text-foreground" : "border-border text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {p.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
                <SliderField
                  label="Size"
                  value={Math.round(draft.watermark.scale * 100)}
                  min={3}
                  max={60}
                  onChange={(v) => draft.watermark && set("watermark", { ...draft.watermark, scale: v / 100 })}
                  format={(v) => `${v}% width`}
                />
                <SliderField
                  label="Opacity"
                  value={Math.round(draft.watermark.opacity * 100)}
                  min={5}
                  max={100}
                  onChange={(v) => draft.watermark && set("watermark", { ...draft.watermark, opacity: v / 100 })}
                  format={(v) => `${v}%`}
                />
                <SliderField
                  label="Margin"
                  value={Math.round(draft.watermark.margin * 100)}
                  min={0}
                  max={20}
                  onChange={(v) => draft.watermark && set("watermark", { ...draft.watermark, margin: v / 100 })}
                  format={(v) => `${v}%`}
                />
              </div>
            ) : null}
          </Card>

          <Card title="Intro & outro" description="Image (shown for the chosen duration) or short video added before / after each clip.">
            {(["intro", "outro"] as const).map((key) => {
              const b = draft[key];
              const asset = assetsQ.data?.find((a) => a.id === b?.asset_id);
              return (
                <div key={key} className="space-y-3 rounded-lg border border-border p-3">
                  <p className="text-[13px] font-medium">{key === "intro" ? "Intro" : "Outro"}</p>
                  <AssetField
                    label={key === "intro" ? "Intro" : "Outro"}
                    kinds={["image", "video"]}
                    value={b?.asset_id ?? null}
                    onChange={(id) => set(key, id ? { ...(b ?? DEFAULT_BUMPER(id)), asset_id: id } : null)}
                  />
                  {b && asset?.kind !== "video" ? (
                    <SliderField
                      label="Duration"
                      value={b.duration}
                      min={0.5}
                      max={10}
                      step={0.5}
                      onChange={(v) => set(key, { ...b, duration: v })}
                      format={(v) => `${v.toFixed(1)} s`}
                    />
                  ) : b && asset?.duration ? (
                    <p className="text-[11px] text-muted-foreground">Videos play at their own length ({asset.duration.toFixed(1)} s).</p>
                  ) : null}
                </div>
              );
            })}
          </Card>
        </div>

        <aside className="lg:sticky lg:top-[calc(var(--nav-height)+1.5rem)] lg:self-start">
          <p className="mb-2 text-xs font-medium text-muted-foreground">Preview</p>
          <TemplatePreview template={draft} assets={assetsQ.data ?? []} fonts={fonts} width={260} className="mx-auto w-fit lg:mx-0" />
          <p className="mt-2 max-w-[260px] text-[11px] leading-relaxed text-muted-foreground">
            Approximate mock-up. The exported clip is rendered with FFmpeg using the same fonts and positions.
          </p>
        </aside>
      </div>
    </PageContainer>
  );
}
