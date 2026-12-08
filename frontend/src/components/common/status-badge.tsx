import type { ClipStatus, JobStatus, ProjectStatus, StageStatus } from "@/lib/api/types";
import { cn } from "@/lib/utils";

export type AnyStatus = JobStatus | ProjectStatus | ClipStatus | StageStatus;

type Tone = "neutral" | "active" | "success" | "warning" | "danger" | "accent";

const STATUS: Record<AnyStatus, { label: string; tone: Tone; pulse?: boolean }> = {
  // project
  draft: { label: "Draft", tone: "neutral" },
  queued: { label: "Queued", tone: "neutral" },
  processing: { label: "Processing", tone: "active", pulse: true },
  ready: { label: "Ready", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  interrupted: { label: "Interrupted", tone: "warning" },
  // job
  running: { label: "Running", tone: "active", pulse: true },
  succeeded: { label: "Completed", tone: "success" },
  needs_attention: { label: "Needs attention", tone: "warning" },
  // stage
  pending: { label: "Pending", tone: "neutral" },
  done: { label: "Done", tone: "success" },
  skipped: { label: "Skipped", tone: "neutral" },
  // clip
  proposed: { label: "Proposed", tone: "neutral" },
  approved: { label: "Approved", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
  exported: { label: "Exported", tone: "accent" },
};

const TONES: Record<Tone, { badge: string; dot: string }> = {
  neutral: { badge: "border-border bg-muted/60 text-muted-foreground", dot: "bg-muted-foreground/70" },
  active: { badge: "border-primary/30 bg-primary/10 text-primary", dot: "bg-primary" },
  accent: { badge: "border-primary/30 bg-primary/10 text-primary", dot: "bg-primary" },
  success: { badge: "border-success/30 bg-success/10 text-success", dot: "bg-success" },
  warning: { badge: "border-warning/30 bg-warning/10 text-warning", dot: "bg-warning" },
  danger: { badge: "border-destructive/30 bg-destructive/10 text-destructive", dot: "bg-destructive" },
};

export function statusLabel(status: AnyStatus): string {
  return STATUS[status]?.label ?? status;
}

export interface StatusBadgeProps {
  status: AnyStatus;
  /** Override the label (e.g. "Rendering"). */
  label?: string;
  className?: string;
}

/** Pill with a colored dot for job / project / clip / stage statuses. Active states pulse. */
export function StatusBadge({ status, label, className }: StatusBadgeProps) {
  const meta = STATUS[status] ?? { label: status, tone: "neutral" as const };
  const tone = TONES[meta.tone];
  return (
    <span
      className={cn(
        "inline-flex h-5 shrink-0 items-center gap-1.5 rounded-full border px-2 text-[11px] font-medium whitespace-nowrap",
        tone.badge,
        className,
      )}
    >
      <span className={cn("size-1.5 rounded-full", tone.dot, meta.pulse && "animate-pulse-dot")} aria-hidden />
      {label ?? meta.label}
    </span>
  );
}
