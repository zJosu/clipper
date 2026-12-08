"use client";

import { Sparkles } from "lucide-react";
import { useId } from "react";

import { Textarea } from "@/components/ui/textarea";
import { LIMITS } from "@/lib/api/constants";
import { cn } from "@/lib/utils";

/** Example instructions (kept in the user's language from the product spec). */
export const INSTRUCTION_EXAMPLES: readonly string[] = [
  "Extrae los momentos más interesantes de GTA VI",
  "Busca únicamente noticias y novedades confirmadas",
  "Encuentra curiosidades sobre Vice City",
  "Selecciona escenas visualmente espectaculares",
  "Busca fragmentos en los que se hable de físicas y realismo",
  "Extrae las partes más polémicas",
  "Ignora las introducciones y promociones del creador",
];

export interface InstructionsFieldProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  /** Hide the label row (when the container already has a title). */
  hideLabel?: boolean;
  className?: string;
}

/** Optional AI instructions textarea with clickable example chips (appended on click). */
export function InstructionsField({ value, onChange, disabled, hideLabel, className }: InstructionsFieldProps) {
  const id = useId();
  const max = LIMITS.instructionsMaxLength;

  const addExample = (example: string) => {
    const trimmed = value.trim();
    if (trimmed.includes(example)) return;
    const next = trimmed ? `${trimmed}${/[.!?]$/.test(trimmed) ? "" : "."} ${example}.` : `${example}.`;
    onChange(next.slice(0, max));
  };

  return (
    <div className={cn("space-y-2.5", className)}>
      {!hideLabel ? (
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={id} className="flex items-center gap-1.5 text-[13px] font-medium">
            <Sparkles className="size-3.5 text-primary" aria-hidden />
            Instructions for the AI
            <span className="font-normal text-muted-foreground">(optional)</span>
          </label>
          <span className={cn("text-xs tabular-nums text-muted-foreground", value.length > max * 0.9 && "text-warning")}>
            {value.length}/{max}
          </span>
        </div>
      ) : null}
      <Textarea
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value.slice(0, max))}
        placeholder="Describe what to look for, e.g. “Find the funniest reactions and skip sponsor segments”"
        disabled={disabled}
        rows={3}
        className="min-h-20 resize-y"
      />
      <div className="flex flex-wrap gap-1.5" aria-label="Example instructions">
        {INSTRUCTION_EXAMPLES.map((ex) => {
          const used = value.includes(ex);
          return (
            <button
              key={ex}
              type="button"
              disabled={disabled || used}
              onClick={() => addExample(ex)}
              className={cn(
                "rounded-full border border-border bg-surface-2/50 px-2.5 py-1 text-left text-xs text-muted-foreground transition-colors duration-150 outline-none",
                "hover:border-primary/40 hover:bg-primary/8 hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50",
                "disabled:cursor-default disabled:border-primary/30 disabled:bg-primary/8 disabled:text-foreground/70",
              )}
            >
              {ex}
            </button>
          );
        })}
      </div>
    </div>
  );
}
