"use client";

import { useId, useState, type ReactNode } from "react";

import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { formatTimestamp, parseTimestamp } from "@/lib/format";
import { isHexColor } from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

/** Titled group inside an inspector tab. */
export function Section({
  title,
  description,
  action,
  children,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("space-y-3 border-b border-border px-4 py-4 last:border-b-0", className)}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[13px] font-semibold text-foreground">{title}</h3>
          {description ? <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p> : null}
        </div>
        {action ? <div className="flex shrink-0 items-center gap-1">{action}</div> : null}
      </div>
      {children}
    </section>
  );
}

export function FieldLabel({
  htmlFor,
  id,
  children,
  hint,
}: {
  htmlFor?: string;
  id?: string;
  children: ReactNode;
  hint?: ReactNode;
}) {
  return (
    <div className="flex items-baseline justify-between gap-2">
      <Label id={id} htmlFor={htmlFor} className="text-xs font-medium text-muted-foreground">
        {children}
      </Label>
      {hint ? <span className="text-[11px] text-muted-foreground tabular-nums">{hint}</span> : null}
    </div>
  );
}

export interface SliderFieldProps {
  label: ReactNode;
  value: number;
  min: number;
  max: number;
  step?: number;
  onChange: (value: number) => void;
  format?: (value: number) => string;
  disabled?: boolean;
  description?: ReactNode;
}

export function SliderField({ label, value, min, max, step = 1, onChange, format, disabled, description }: SliderFieldProps) {
  const labelId = useId();
  return (
    <div className="space-y-2">
      {/* a <label for> cannot name the Radix thumb (a span with role="slider"): use aria-labelledby */}
      <FieldLabel id={labelId} hint={format ? format(value) : value}>
        {label}
      </FieldLabel>
      <Slider
        aria-labelledby={labelId}
        thumbValueText={format ? (v) => format(v) : undefined}
        value={[value]}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        onValueChange={(v) => {
          const next = v[0];
          if (typeof next === "number" && next !== value) onChange(next);
        }}
      />
      {description ? <p className="text-[11px] leading-relaxed text-muted-foreground">{description}</p> : null}
    </div>
  );
}

export function SwitchRow({
  label,
  description,
  checked,
  onCheckedChange,
  disabled,
}: {
  label: ReactNode;
  description?: ReactNode;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <Label htmlFor={id} className="text-[13px] font-medium text-foreground">
          {label}
        </Label>
        {description ? <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p> : null}
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} className="mt-0.5" />
    </div>
  );
}

/** Hex colour: native picker swatch + validated text input. */
export function ColorField({
  label,
  value,
  onChange,
  disabled,
}: {
  label: ReactNode;
  value: string;
  onChange: (hex: string) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const [text, setText] = useState<string | null>(null);
  const shown = text ?? value.toUpperCase();
  const invalid = text !== null && !isHexColor(text);
  return (
    <div className="space-y-1.5">
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <div
        className={cn(
          "flex h-8 items-center gap-2 rounded-lg border border-input bg-input/30 pr-2 pl-1 transition-colors focus-within:border-ring",
          invalid && "border-destructive",
          disabled && "opacity-50",
        )}
      >
        <label className="relative size-6 shrink-0 cursor-pointer overflow-hidden rounded-md ring-1 ring-white/15">
          <span className="absolute inset-0" style={{ backgroundColor: isHexColor(value) ? value : "#000000" }} />
          <input
            type="color"
            value={isHexColor(value) ? value.toLowerCase() : "#000000"}
            disabled={disabled}
            onChange={(e) => {
              setText(null);
              onChange(e.target.value.toUpperCase());
            }}
            className="absolute inset-0 cursor-pointer opacity-0"
            aria-label={typeof label === "string" ? `${label} picker` : "Colour picker"}
          />
        </label>
        <input
          id={id}
          value={shown}
          disabled={disabled}
          spellCheck={false}
          maxLength={7}
          onChange={(e) => {
            const v = e.target.value.startsWith("#") ? e.target.value : `#${e.target.value}`;
            setText(v);
            if (isHexColor(v)) onChange(v.toUpperCase());
          }}
          onBlur={() => setText(null)}
          aria-invalid={invalid || undefined}
          className="min-w-0 flex-1 bg-transparent font-mono text-xs text-foreground uppercase outline-none"
        />
      </div>
    </div>
  );
}

/**
 * Timestamp input (mm:ss.ss). Commits on blur / Enter after validation; Escape reverts.
 * `validate` returns an error message or null.
 */
export function TimeField({
  label,
  value,
  onCommit,
  validate,
  decimals = 2,
  className,
  compact,
}: {
  label?: ReactNode;
  value: number;
  onCommit: (seconds: number) => void;
  validate?: (seconds: number) => string | null;
  decimals?: 1 | 2 | 3;
  className?: string;
  compact?: boolean;
}) {
  const id = useId();
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const formatted = formatTimestamp(value, { decimals, forceDecimals: true });
  const commit = () => {
    if (text === null) return;
    const parsed = parseTimestamp(text);
    if (parsed === null) {
      setError("Use mm:ss.ss");
      return;
    }
    const msg = validate?.(parsed) ?? null;
    if (msg) {
      setError(msg);
      return;
    }
    setError(null);
    setText(null);
    if (Math.abs(parsed - value) > 1e-6) onCommit(parsed);
  };
  return (
    <div className={cn("space-y-1", className)}>
      {label ? <FieldLabel htmlFor={id}>{label}</FieldLabel> : null}
      <input
        id={id}
        inputMode="decimal"
        spellCheck={false}
        value={text ?? formatted}
        onChange={(e) => {
          setText(e.target.value);
          setError(null);
        }}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          } else if (e.key === "Escape") {
            setText(null);
            setError(null);
          }
        }}
        aria-invalid={error ? true : undefined}
        title={error ?? undefined}
        className={cn(
          "w-full rounded-lg border border-input bg-input/30 font-mono text-xs text-foreground tabular-nums transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/40 aria-invalid:border-destructive",
          compact ? "h-7 px-2" : "h-8 px-2.5",
        )}
      />
      {error ? <p className="text-[11px] text-destructive">{error}</p> : null}
    </div>
  );
}
