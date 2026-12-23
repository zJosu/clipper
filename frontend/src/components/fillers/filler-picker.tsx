"use client";

import { ArrowDownToLine, ArrowUpToLine, Loader2, Upload } from "lucide-react";
import { useId, useRef } from "react";

import { SliderField } from "@/components/editor/inspector/fields";
import { VIDEO_ACCEPT } from "@/components/templates/asset-field";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useFillers, useUploadAsset } from "@/lib/api/hooks";
import type { FillerKind, FillerOption, FillerSpec } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";

/** Defaults of a new filler (mirror ``FillerSpec`` in backend/app/schemas/composition.py). */
export const DEFAULT_FILLER: Omit<FillerSpec, "kind" | "ref"> = { ratio: 0.5, position: "bottom", offset: 0 };
export const FILLER_RATIO_MIN = 0.3;
export const FILLER_RATIO_MAX = 0.75;
/** Length of the built-in loops (``fillers.DURATION_S``); listed without a duration until first generated. */
const BUILTIN_DURATION_S = 60;

const NONE = "none";
const GROUPS: Array<{ kind: FillerKind; label: string }> = [
  { kind: "builtin", label: "Satisfying loops" },
  { kind: "asset", label: "Your videos" },
  { kind: "project", label: "Other projects" },
];

const keyOf = (kind: FillerKind, ref: string) => `${kind}:${ref}`;
const pct = (v: number) => `${Math.round(v * 100)}%`;

export function fillerOptionOf(spec: FillerSpec | null, options: readonly FillerOption[] | undefined): FillerOption | null {
  if (!spec || !options) return null;
  return options.find((o) => o.kind === spec.kind && o.ref === spec.ref) ?? null;
}

/**
 * Split-screen controls: which filler video goes in the other half of the frame, how tall the clip panel is and
 * whether the filler sits below or above it. ``showOffset`` adds a "start at" slider (per-clip editing).
 */
export function FillerPicker({
  value,
  onChange,
  excludeProject = null,
  showOffset = false,
  disabled = false,
}: {
  value: FillerSpec | null;
  onChange: (next: FillerSpec | null) => void;
  excludeProject?: string | null;
  showOffset?: boolean;
  disabled?: boolean;
}) {
  const selectId = useId();
  const { data: options, isLoading } = useFillers(excludeProject);
  const current = fillerOptionOf(value, options);
  const missing = value !== null && options !== undefined && current === null;
  const selected = value ? keyOf(value.kind, value.ref) : NONE;
  const duration = current?.duration ?? (current?.kind === "builtin" ? BUILTIN_DURATION_S : null);
  const upload = useUploadAsset();
  const fileRef = useRef<HTMLInputElement>(null);
  const uploading = upload.state.status === "uploading";

  const uploadVideo = async (file: File) => {
    const asset = await upload.start(file);
    if (asset && asset.kind === "video") {
      onChange({ ...DEFAULT_FILLER, ...(value ?? {}), kind: "asset", ref: asset.id, offset: 0 });
    }
  };

  const pick = (key: string) => {
    if (key === NONE) return onChange(null);
    const opt = options?.find((o) => keyOf(o.kind, o.ref) === key);
    if (!opt) return;
    onChange({ ...DEFAULT_FILLER, ...(value ?? {}), kind: opt.kind, ref: opt.ref, offset: 0 });
  };

  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor={selectId} className="text-xs font-medium text-muted-foreground">
            Filler video
          </Label>
          <Button
            size="xs"
            variant="ghost"
            disabled={disabled || uploading}
            onClick={() => fileRef.current?.click()}
            title="Upload a video to use as filler (gameplay, loops…)"
          >
            {uploading ? <Loader2 className="animate-spin" aria-hidden /> : <Upload aria-hidden />}
            {uploading && upload.state.status === "uploading"
              ? `Uploading ${Math.round(upload.state.progress.fraction * 100)}%`
              : "Upload video"}
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept={VIDEO_ACCEPT}
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void uploadVideo(file);
            }}
          />
        </div>
        <Select value={selected} onValueChange={pick} disabled={disabled || isLoading}>
          <SelectTrigger id={selectId} className="w-full" aria-label="Filler video">
            <SelectValue placeholder={isLoading ? "Loading…" : "None"} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>None (full-frame clip)</SelectItem>
            {missing && value ? (
              <SelectItem value={selected} disabled>
                Missing video
              </SelectItem>
            ) : null}
            {GROUPS.map(({ kind, label }) => {
              const items = options?.filter((o) => o.kind === kind) ?? [];
              if (items.length === 0) return null;
              return (
                <SelectGroup key={kind}>
                  <SelectSeparator />
                  <SelectLabel>{label}</SelectLabel>
                  {items.map((o) => (
                    <SelectItem key={keyOf(o.kind, o.ref)} value={keyOf(o.kind, o.ref)}>
                      <span className="truncate">{o.label}</span>
                      {o.duration && kind !== "builtin" ? (
                        <span className="ml-auto pl-2 text-[11px] text-muted-foreground tabular-nums">
                          {formatTimestamp(o.duration)}
                        </span>
                      ) : null}
                    </SelectItem>
                  ))}
                </SelectGroup>
              );
            })}
          </SelectContent>
        </Select>
        {upload.state.status === "error" ? (
          <p className="text-[11px] leading-relaxed text-destructive">{upload.state.error.message}</p>
        ) : null}
        {missing ? (
          <p className="text-[11px] leading-relaxed text-warning">
            The chosen video no longer exists. Pick another one or remove the filler.
          </p>
        ) : null}
      </div>

      {value ? (
        <>
          <SliderField
            label="Clip height"
            value={value.ratio}
            min={FILLER_RATIO_MIN}
            max={FILLER_RATIO_MAX}
            step={0.01}
            format={pct}
            disabled={disabled}
            onChange={(v) => onChange({ ...value, ratio: Math.round(v * 100) / 100 })}
          />
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={value.position}
            onValueChange={(v) => v && onChange({ ...value, position: v as FillerSpec["position"] })}
            className="w-full"
            aria-label="Filler position"
            disabled={disabled}
          >
            <ToggleGroupItem value="bottom" className="flex-1 gap-1.5 text-xs">
              <ArrowDownToLine className="size-3.5" aria-hidden /> Filler below
            </ToggleGroupItem>
            <ToggleGroupItem value="top" className="flex-1 gap-1.5 text-xs">
              <ArrowUpToLine className="size-3.5" aria-hidden /> Filler above
            </ToggleGroupItem>
          </ToggleGroup>
          {showOffset && duration ? (
            <SliderField
              label="Filler starts at"
              value={Math.min(value.offset, duration)}
              min={0}
              max={Math.max(1, Math.floor(duration))}
              step={0.5}
              format={(v) => formatTimestamp(v)}
              disabled={disabled}
              onChange={(v) => onChange({ ...value, offset: Math.round(v * 10) / 10 })}
            />
          ) : null}
        </>
      ) : null}
    </div>
  );
}
