import { scoreColor } from "@/lib/format";
import { cn } from "@/lib/utils";

export interface ScoreBadgeProps {
  /** 0-100 heuristic score */
  score: number | null | undefined;
  /** Optional label shown before the number (e.g. "Hook"). */
  label?: string;
  size?: "sm" | "md" | "lg";
  className?: string;
}

const SIZES = {
  sm: "h-5 gap-1 px-1.5 text-[11px]",
  md: "h-6 gap-1.5 px-2 text-xs",
  lg: "h-8 gap-2 px-2.5 text-sm",
} as const;

/**
 * Heuristic score pill colored by tier. Scores are estimates, not virality guarantees —
 * the title attribute says so for hover.
 */
export function ScoreBadge({ score, label, size = "md", className }: ScoreBadgeProps) {
  const c = scoreColor(score);
  const value = typeof score === "number" && Number.isFinite(score) ? Math.round(score) : null;
  return (
    <span
      title={`${label ? `${label}: ` : ""}${value ?? "–"}/100 · ${c.label} (heuristic estimate)`}
      className={cn(
        "inline-flex shrink-0 items-center rounded-full border font-medium tabular-nums",
        SIZES[size],
        c.bg,
        c.border,
        c.text,
        className,
      )}
    >
      {label ? <span className="font-normal text-muted-foreground">{label}</span> : null}
      <span className="font-semibold">{value ?? "–"}</span>
    </span>
  );
}

/** Thin horizontal meter for a 0-100 score (used in score breakdowns). */
export function ScoreMeter({ score, className }: { score: number | null | undefined; className?: string }) {
  const c = scoreColor(score);
  const pct = typeof score === "number" && Number.isFinite(score) ? Math.min(100, Math.max(0, score)) : 0;
  return (
    <div
      className={cn("h-1.5 w-full overflow-hidden rounded-full bg-muted", className)}
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
    >
      <div className={cn("h-full rounded-full transition-[width] duration-300", c.fill)} style={{ width: `${pct}%` }} />
    </div>
  );
}
