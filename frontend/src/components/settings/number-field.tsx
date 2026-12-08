"use client";

import { useState, type KeyboardEvent } from "react";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export interface NumberFieldProps {
  value: number;
  onCommit: (value: number) => void;
  min: number;
  max: number;
  step?: number;
  /** Unit shown inside the field ("s", "%"). */
  suffix?: string;
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
  id?: string;
}

function clamp(v: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, v));
}

/**
 * Numeric input that lets the user type freely and commits a clamped value on blur / Enter.
 * The draft text is only kept while the field is being edited, so external value changes always show.
 */
export function NumberField({
  value,
  onCommit,
  min,
  max,
  step = 1,
  suffix,
  disabled,
  className,
  id,
  ...aria
}: NumberFieldProps) {
  const [draft, setDraft] = useState<string | null>(null);

  const commit = () => {
    if (draft === null) return;
    const parsed = Number(draft.replace(",", "."));
    setDraft(null);
    if (draft.trim() === "" || !Number.isFinite(parsed)) return;
    const stepped = step >= 1 ? Math.round(parsed) : Math.round(parsed / step) * step;
    const next = clamp(stepped, min, max);
    if (next !== value) onCommit(next);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commit();
    } else if (e.key === "Escape") {
      setDraft(null);
    } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const delta = (e.key === "ArrowUp" ? 1 : -1) * step * (e.shiftKey ? 10 : 1);
      setDraft(null);
      const next = clamp(value + delta, min, max);
      if (next !== value) onCommit(next);
    }
  };

  return (
    <div className={cn("relative", className)}>
      <Input
        id={id}
        inputMode="decimal"
        value={draft ?? String(value)}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={onKeyDown}
        disabled={disabled}
        aria-label={aria["aria-label"]}
        className={cn("h-8 tabular-nums", suffix && "pr-7")}
      />
      {suffix ? (
        <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs text-muted-foreground">
          {suffix}
        </span>
      ) : null}
    </div>
  );
}
