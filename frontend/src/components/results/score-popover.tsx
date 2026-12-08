"use client";

import { Info } from "lucide-react";

import { ScoreBadge, ScoreMeter } from "@/components/common";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { ClipScores } from "@/lib/api/types";
import { scoreColor } from "@/lib/format";
import { cn } from "@/lib/utils";

const ROWS: ReadonlyArray<{ key: keyof ClipScores; label: string; hint: string }> = [
  { key: "interest", label: "Interest", hint: "How compelling the moment is" },
  { key: "retention", label: "Retention", hint: "Self-contained, good pacing, few dead spots" },
  { key: "visual_quality", label: "Visual", hint: "Sharpness, exposure and motion" },
  { key: "hook", label: "Hook", hint: "Strength of the first seconds" },
];

/** Overall score badge that opens a breakdown of the heuristic sub-scores. */
export function ScorePopover({ scores, className }: { scores: ClipScores; className?: string }) {
  const rows = scores.instruction_match !== null
    ? [...ROWS, { key: "instruction_match" as const, label: "Instructions", hint: "Match with your instructions" }]
    : ROWS;
  const overall = scoreColor(scores.overall);

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`Score ${Math.round(scores.overall)} of 100 — show breakdown`}
          className={cn("rounded-full outline-none focus-visible:ring-3 focus-visible:ring-ring/50", className)}
        >
          <ScoreBadge score={scores.overall} size="sm" className="cursor-pointer bg-background/85 backdrop-blur transition-colors hover:brightness-125" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-64 gap-3 p-3.5">
        <div className="flex items-baseline justify-between">
          <p className="text-xs font-medium text-muted-foreground">Overall score</p>
          <p className="text-lg font-semibold tabular-nums">
            <span className={overall.text}>{Math.round(scores.overall)}</span>
            <span className="text-xs font-normal text-muted-foreground">/100 · {overall.label}</span>
          </p>
        </div>
        <ul className="space-y-2.5">
          {rows.map((row) => {
            const value = scores[row.key];
            return (
              <li key={row.key} className="space-y-1" title={row.hint}>
                <div className="flex justify-between text-xs">
                  <span>{row.label}</span>
                  <span className="text-muted-foreground tabular-nums">{value === null ? "–" : Math.round(value)}</span>
                </div>
                <ScoreMeter score={value} />
              </li>
            );
          })}
        </ul>
        <p className="flex items-start gap-1.5 border-t border-border pt-2.5 text-[11px] leading-snug text-muted-foreground">
          <Info className="mt-px size-3 shrink-0" aria-hidden />
          Heuristic estimates — not virality guarantees.
        </p>
      </PopoverContent>
    </Popover>
  );
}
