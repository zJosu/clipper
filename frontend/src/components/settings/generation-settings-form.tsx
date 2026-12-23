"use client";

import { Check, ExternalLink } from "lucide-react";
import Link from "next/link";
import { useId, useState, type ReactNode } from "react";

import { FillerPicker } from "@/components/fillers/filler-picker";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import {
  ASPECT_RATIOS,
  LIMITS,
  REFRAME_METHOD_LABELS,
  RESOLUTION_LABELS,
  RESOLUTIONS,
  SUBTITLE_PRESET_IDS,
  SUBTITLE_PRESET_LABELS,
} from "@/lib/api/constants";
import { useContentTypes, useSubtitlePresets, useTemplates } from "@/lib/api/hooks";
import type { AspectRatio, GenerationSettings, ReframeMethod, SubtitlePresetId } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { LANGUAGES } from "./languages";
import { NumberField } from "./number-field";

const CLIP_COUNT_PRESETS = [3, 5, 10] as const;

/** Reframe methods in display order with a one-line explanation. */
const REFRAME_OPTIONS: ReadonlyArray<{ value: ReframeMethod; description: string }> = [
  { value: "smart", description: "Follows faces and motion automatically." },
  { value: "center", description: "Static crop from the center of the frame." },
  { value: "fit", description: "Whole frame over a blurred copy of the video." },
  { value: "split", description: "Two stacked regions, e.g. facecam over gameplay." },
  { value: "manual", description: "Starts centered; position the crop in the editor." },
];

const ASPECT_SHORT: Record<AspectRatio, string> = {
  "9:16": "Shorts, TikTok, Reels",
  "1:1": "Feed posts",
  "4:5": "Instagram feed",
  "16:9": "Landscape",
};

export interface GenerationSettingsFormProps {
  value: GenerationSettings;
  onChange: (next: GenerationSettings) => void;
  disabled?: boolean;
  /** Single-column layout for narrow containers (dialogs). */
  compact?: boolean;
  className?: string;
}

/**
 * Controlled editor for GenerationSettings. Used by the dashboard (Advanced settings),
 * the settings page (defaults) and the re-analyze dialog.
 */
export function GenerationSettingsForm({ value, onChange, disabled, compact, className }: GenerationSettingsFormProps) {
  const set = <K extends keyof GenerationSettings>(key: K, v: GenerationSettings[K]) => onChange({ ...value, [key]: v });

  return (
    <div className={cn("grid gap-x-8 gap-y-6", !compact && "md:grid-cols-2", className)}>
      <ClipCountField value={value.clip_count} onChange={(v) => set("clip_count", v)} disabled={disabled} />
      <DurationField
        min={value.min_duration}
        max={value.max_duration}
        onChange={(min, max) => onChange({ ...value, min_duration: min, max_duration: max })}
        disabled={disabled}
      />

      <Field label="Format" className={cn(!compact && "md:col-span-2")}>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="radiogroup" aria-label="Format">
          {ASPECT_RATIOS.map((ar) => (
            <ChoiceCard
              key={ar}
              selected={value.aspect_ratio === ar}
              onSelect={() => set("aspect_ratio", ar)}
              disabled={disabled}
              className="flex items-center gap-3"
            >
              <AspectIcon ratio={ar} active={value.aspect_ratio === ar} />
              <span className="min-w-0">
                <span className="block text-sm font-medium tabular-nums">{ar}</span>
                <span className="block truncate text-[11px] text-muted-foreground">{ASPECT_SHORT[ar]}</span>
              </span>
            </ChoiceCard>
          ))}
        </div>
      </Field>

      <Field label="Resolution">
        <Segmented
          options={RESOLUTIONS.map((r) => ({ value: r, label: RESOLUTION_LABELS[r] }))}
          value={value.resolution}
          onChange={(r) => set("resolution", r)}
          disabled={disabled}
          ariaLabel="Resolution"
        />
      </Field>

      <Field label="Minimum relevance" hint={`${value.min_score}/100`}>
        <Slider
          value={[value.min_score]}
          min={LIMITS.minScore.min}
          max={LIMITS.minScore.max}
          step={5}
          onValueChange={([v]) => set("min_score", v)}
          disabled={disabled}
          aria-label="Minimum relevance score"
          className="py-2"
        />
        <p className="text-xs text-muted-foreground">Clips with a lower heuristic score are discarded.</p>
      </Field>

      <Field label="Source language">
        <LanguageSelect
          value={value.source_language}
          onChange={(v) => set("source_language", v)}
          nullLabel="Detect automatically"
          disabled={disabled}
          ariaLabel="Source language"
        />
      </Field>

      <Field label="Subtitle language">
        <LanguageSelect
          value={value.subtitle_language}
          onChange={(v) => set("subtitle_language", v)}
          nullLabel="Same as source"
          disabled={disabled || !value.subtitles_enabled}
          ariaLabel="Subtitle language"
        />
        {value.subtitle_language && value.subtitles_enabled ? (
          <p className="text-xs text-muted-foreground">
            Subtitles are translated with the local LLM; per-word highlighting is disabled for translations.
          </p>
        ) : null}
      </Field>

      <div className={cn("grid gap-3 sm:grid-cols-2", !compact && "md:col-span-2")}>
        <ToggleRow
          label="Subtitles"
          description="Burn animated captions into the clips."
          checked={value.subtitles_enabled}
          onCheckedChange={(v) => set("subtitles_enabled", v)}
          disabled={disabled}
        />
        <ToggleRow
          label="Remove silences"
          description="Cut pauses longer than the silence threshold."
          checked={value.remove_silences}
          onCheckedChange={(v) => set("remove_silences", v)}
          disabled={disabled}
        />
        <ToggleRow
          label="Automatic hook text"
          description="Adds an editable hook title at the start of each clip."
          checked={value.auto_hook}
          onCheckedChange={(v) => set("auto_hook", v)}
          disabled={disabled}
        />
        <ToggleRow
          label="Automatic zooms"
          description="Suggests punch-in zooms on emphatic moments (editable)."
          checked={value.auto_zoom}
          onCheckedChange={(v) => set("auto_zoom", v)}
          disabled={disabled}
        />
        <ToggleRow
          label="Motion graphics (AI)"
          description="Key words pop on screen with an emoji, plus a progress bar and an end call to action (editable)."
          checked={value.auto_motion}
          onCheckedChange={(v) => set("auto_motion", v)}
          disabled={disabled}
        />
      </div>

      <TemplateField
        value={value.template_id}
        onChange={(v) => set("template_id", v)}
        disabled={disabled}
        className={cn(!compact && "md:col-span-2")}
      />

      <Field label="Split screen" className={cn(!compact && "md:col-span-2")}>
        <FillerPicker value={value.filler} onChange={(v) => set("filler", v)} disabled={disabled} />
        <p className="text-xs text-muted-foreground">
          Every new clip shares the frame with this muted looping video (gameplay, satisfying loops…). Each clip starts the
          filler at a different point; you can change or remove it per clip in the editor.
        </p>
      </Field>

      {value.subtitles_enabled ? (
        <SubtitlePresetField
          value={value.subtitle_style.preset}
          onChange={(style) => set("subtitle_style", style)}
          current={value.subtitle_style}
          disabled={disabled}
          className={cn(!compact && "md:col-span-2")}
        />
      ) : null}

      <Field label="Reframe method" className={cn(!compact && "md:col-span-2")}>
        <div
          className={cn("grid gap-2", compact ? "sm:grid-cols-2" : "sm:grid-cols-2 lg:grid-cols-5")}
          role="radiogroup"
          aria-label="Reframe method"
        >
          {REFRAME_OPTIONS.map((opt) => (
            <ChoiceCard
              key={opt.value}
              selected={value.reframe_method === opt.value}
              onSelect={() => set("reframe_method", opt.value)}
              disabled={disabled}
            >
              <span className="block text-sm font-medium">{REFRAME_METHOD_LABELS[opt.value]}</span>
              <span className="mt-0.5 block text-[11px] leading-snug text-muted-foreground">{opt.description}</span>
            </ChoiceCard>
          ))}
        </div>
      </Field>

      <ContentTypesField
        value={value.content_types}
        onChange={(v) => set("content_types", v)}
        disabled={disabled}
        className={cn(!compact && "md:col-span-2")}
      />
    </div>
  );
}

// =========================================================================== fields
export function Field({
  label,
  hint,
  children,
  className,
  htmlFor,
}: {
  label: ReactNode;
  hint?: ReactNode;
  children: ReactNode;
  className?: string;
  htmlFor?: string;
}) {
  return (
    <div className={cn("space-y-2.5", className)}>
      <div className="flex items-center justify-between gap-2">
        <label htmlFor={htmlFor} className="text-[13px] font-medium text-foreground">
          {label}
        </label>
        {hint ? <span className="text-xs text-muted-foreground tabular-nums">{hint}</span> : null}
      </div>
      {children}
    </div>
  );
}

export function ChoiceCard({
  selected,
  onSelect,
  disabled,
  children,
  className,
}: {
  selected: boolean;
  onSelect: () => void;
  disabled?: boolean;
  children: ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      disabled={disabled}
      onClick={onSelect}
      className={cn(
        "relative rounded-lg border px-3 py-2.5 text-left transition-[background-color,border-color,box-shadow] duration-150 outline-none",
        "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
        selected
          ? "border-primary/60 bg-primary/8 ring-1 ring-primary/20"
          : "border-border bg-surface-2/40 hover:border-foreground/15 hover:bg-surface-2",
        className,
      )}
    >
      {children}
      {selected ? (
        <Check className="absolute top-2 right-2 size-3.5 text-primary" aria-hidden />
      ) : null}
    </button>
  );
}

export function AspectIcon({ ratio, active }: { ratio: AspectRatio; active?: boolean }) {
  const [w, h] = ratio.split(":").map(Number);
  const scale = 22 / Math.max(w, h);
  return (
    <span className="flex size-7 shrink-0 items-center justify-center" aria-hidden>
      <span
        className={cn(
          "rounded-[3px] border-[1.5px] transition-colors duration-150",
          active ? "border-primary bg-primary/15" : "border-muted-foreground/60",
        )}
        style={{ width: Math.round(w * scale), height: Math.round(h * scale) }}
      />
    </span>
  );
}

export function Segmented<T extends string>({
  options,
  value,
  onChange,
  disabled,
  ariaLabel,
}: {
  options: ReadonlyArray<{ value: T; label: string }>;
  value: T;
  onChange: (v: T) => void;
  disabled?: boolean;
  ariaLabel: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className="inline-flex w-full rounded-lg border border-border bg-surface-2/40 p-0.5"
    >
      {options.map((opt) => {
        const selected = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled}
            onClick={() => onChange(opt.value)}
            className={cn(
              "h-7 flex-1 rounded-md px-2.5 text-xs font-medium tabular-nums transition-colors duration-150 outline-none",
              "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
              selected
                ? "bg-primary-solid text-primary-foreground shadow-sm"
                : "text-muted-foreground hover:bg-foreground/5 hover:text-foreground",
            )}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

function ClipCountField({
  value,
  onChange,
  disabled,
}: {
  value: GenerationSettings["clip_count"];
  onChange: (v: GenerationSettings["clip_count"]) => void;
  disabled?: boolean;
}) {
  const isPreset = value === "auto" || (CLIP_COUNT_PRESETS as readonly number[]).includes(value);
  const [customMode, setCustomMode] = useState(!isPreset);
  const custom = customMode || !isPreset;
  const selected = custom ? "custom" : String(value);
  const options = [
    { value: "auto", label: "Auto" },
    ...CLIP_COUNT_PRESETS.map((n) => ({ value: String(n), label: String(n) })),
    { value: "custom", label: "Custom" },
  ];

  return (
    <Field label="Number of clips" hint={value === "auto" ? "Based on length and scores (max 12)" : undefined}>
      <Segmented
        options={options}
        value={selected}
        ariaLabel="Number of clips"
        disabled={disabled}
        onChange={(v) => {
          if (v === "custom") {
            setCustomMode(true);
            if (value === "auto") onChange(8);
            return;
          }
          setCustomMode(false);
          onChange(v === "auto" ? "auto" : Number(v));
        }}
      />
      {custom ? (
        <div className="flex items-center gap-2 animate-fade-in">
          <NumberField
            value={typeof value === "number" ? value : 8}
            onCommit={onChange}
            min={LIMITS.clipCount.min}
            max={LIMITS.clipCount.max}
            disabled={disabled}
            aria-label="Custom number of clips"
            className="w-24"
          />
          <span className="text-xs text-muted-foreground">
            clips ({LIMITS.clipCount.min}–{LIMITS.clipCount.max})
          </span>
        </div>
      ) : null}
    </Field>
  );
}

function DurationField({
  min,
  max,
  onChange,
  disabled,
}: {
  min: number;
  max: number;
  onChange: (min: number, max: number) => void;
  disabled?: boolean;
}) {
  const lo = LIMITS.minDuration.min;
  const hi = LIMITS.maxDuration.max;
  return (
    <Field label="Clip duration" hint={`${min}–${max} s`}>
      <Slider
        value={[min, max]}
        min={lo}
        max={hi}
        step={1}
        minStepsBetweenThumbs={3}
        onValueChange={([a, b]) =>
          onChange(Math.min(a, LIMITS.minDuration.max), Math.max(b, LIMITS.maxDuration.min))
        }
        disabled={disabled}
        thumbLabels={["Minimum clip duration", "Maximum clip duration"]}
        thumbValueText={(v) => `${v} seconds`}
        className="py-2"
      />
      <div className="flex items-center gap-2">
        <NumberField
          value={min}
          onCommit={(v) => onChange(v, Math.max(max, v + 3))}
          min={LIMITS.minDuration.min}
          max={LIMITS.minDuration.max}
          suffix="s"
          disabled={disabled}
          aria-label="Minimum clip duration"
          className="w-24"
        />
        <span className="text-xs text-muted-foreground">to</span>
        <NumberField
          value={max}
          onCommit={(v) => onChange(Math.min(min, Math.max(LIMITS.minDuration.min, v - 3)), v)}
          min={LIMITS.maxDuration.min}
          max={LIMITS.maxDuration.max}
          suffix="s"
          disabled={disabled}
          aria-label="Maximum clip duration"
          className="w-24"
        />
      </div>
    </Field>
  );
}

const NULL_LANG = "__null__";

function LanguageSelect({
  value,
  onChange,
  nullLabel,
  disabled,
  ariaLabel,
}: {
  value: string | null;
  onChange: (v: string | null) => void;
  nullLabel: string;
  disabled?: boolean;
  ariaLabel: string;
}) {
  const known = !value || LANGUAGES.some((l) => l.code === value);
  return (
    <Select
      value={value ?? NULL_LANG}
      onValueChange={(v) => onChange(v === NULL_LANG ? null : v)}
      disabled={disabled}
    >
      <SelectTrigger className="w-full" aria-label={ariaLabel}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="max-h-72">
        <SelectItem value={NULL_LANG}>{nullLabel}</SelectItem>
        {!known && value ? <SelectItem value={value}>{value.toUpperCase()}</SelectItem> : null}
        {LANGUAGES.map((l) => (
          <SelectItem key={l.code} value={l.code}>
            {l.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function ToggleRow({
  label,
  description,
  checked,
  onCheckedChange,
  disabled,
}: {
  label: string;
  description: string;
  checked: boolean;
  onCheckedChange: (v: boolean) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <div className="flex items-center justify-between gap-4 rounded-lg border border-border bg-surface-2/40 px-3 py-2.5">
      <label htmlFor={id} className="min-w-0 cursor-pointer">
        <span className="block text-[13px] font-medium">{label}</span>
        <span className="block text-xs text-muted-foreground">{description}</span>
      </label>
      <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} />
    </div>
  );
}

function SubtitlePresetField({
  value,
  current,
  onChange,
  disabled,
  className,
}: {
  value: SubtitlePresetId;
  current: GenerationSettings["subtitle_style"];
  onChange: (style: GenerationSettings["subtitle_style"]) => void;
  disabled?: boolean;
  className?: string;
}) {
  const presets = useSubtitlePresets();
  return (
    <Field label="Subtitle style" className={className}>
      <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Subtitle style">
        {SUBTITLE_PRESET_IDS.map((id) => {
          const selected = value === id;
          return (
            <button
              key={id}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={disabled}
              onClick={() => onChange(presets.data?.[id] ?? { ...current, preset: id })}
              className={cn(
                "h-7 rounded-full border px-3 text-xs font-medium transition-colors duration-150 outline-none",
                "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
                selected
                  ? "border-primary/60 bg-primary/12 text-foreground"
                  : "border-border text-muted-foreground hover:border-foreground/15 hover:text-foreground",
              )}
            >
              {SUBTITLE_PRESET_LABELS[id]}
            </button>
          );
        })}
      </div>
      <p className="text-xs text-muted-foreground">Fine-tune fonts, colors and position per clip in the editor.</p>
    </Field>
  );
}

function ContentTypesField({
  value,
  onChange,
  disabled,
  className,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  disabled?: boolean;
  className?: string;
}) {
  const types = useContentTypes();
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);

  return (
    <Field
      label="Content to prioritize"
      hint={value.length ? `${value.length} selected` : "Any"}
      className={className}
    >
      {types.isPending ? (
        <div className="flex flex-wrap gap-2" aria-hidden>
          {Array.from({ length: 8 }, (_, i) => (
            <Skeleton key={i} className="h-7 w-24 rounded-full" />
          ))}
        </div>
      ) : types.isError ? (
        <p className="text-xs text-destructive">Couldn&apos;t load content types. They will be ignored.</p>
      ) : (
        <div className="flex flex-wrap gap-2">
          {types.data.map((t) => {
            const selected = value.includes(t.id);
            return (
              <button
                key={t.id}
                type="button"
                aria-pressed={selected}
                disabled={disabled}
                onClick={() => toggle(t.id)}
                className={cn(
                  "inline-flex h-7 items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors duration-150 outline-none",
                  "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
                  selected
                    ? "border-primary/60 bg-primary/12 text-foreground"
                    : "border-border text-muted-foreground hover:border-foreground/15 hover:text-foreground",
                )}
              >
                {selected ? <Check className="size-3 text-primary" aria-hidden /> : null}
                {t.label}
              </button>
            );
          })}
          {value.length ? (
            <button
              type="button"
              onClick={() => onChange([])}
              disabled={disabled}
              className="h-7 rounded-full px-2 text-xs text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
            >
              Clear
            </button>
          ) : null}
        </div>
      )}
    </Field>
  );
}

const NO_TEMPLATE = "__none__";

/** Brand template applied to new clips (GET /api/templates); "None" keeps the plain settings. */
function TemplateField({
  value,
  onChange,
  disabled,
  className,
}: {
  value: string | null;
  onChange: (v: string | null) => void;
  disabled?: boolean;
  className?: string;
}) {
  const id = useId();
  const { data: templates, isLoading, isError } = useTemplates();
  const missing = !!value && !!templates && !templates.some((t) => t.id === value);
  return (
    <Field
      label="Brand template"
      htmlFor={id}
      className={className}
      hint={
        <Link
          href="/templates"
          className="inline-flex items-center gap-1 rounded text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
        >
          Manage templates
          <ExternalLink className="size-3" aria-hidden />
        </Link>
      }
    >
      {isLoading ? (
        <Skeleton className="h-9 w-full" />
      ) : (
        <Select
          value={value && !missing ? value : NO_TEMPLATE}
          onValueChange={(v) => onChange(v === NO_TEMPLATE ? null : v)}
          disabled={disabled || isError}
        >
          <SelectTrigger id={id} className="w-full" aria-label="Brand template">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NO_TEMPLATE}>None</SelectItem>
            {(templates ?? []).map((t) => (
              <SelectItem key={t.id} value={t.id}>
                {t.name}
                {t.is_default ? " (default)" : ""}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <p className="text-xs text-muted-foreground">
        {isError
          ? "Templates couldn't be loaded."
          : missing
            ? "The selected template no longer exists; clips use the plain settings."
            : "Subtitle and hook style, watermark and intro/outro applied to every new clip."}
      </p>
    </Field>
  );
}
