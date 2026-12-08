import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface EmptyStateProps {
  icon?: LucideIcon;
  title: ReactNode;
  description?: ReactNode;
  /** Actions (buttons / links) — each must do something real. */
  children?: ReactNode;
  /** "dashed" (default) for page-level empty areas, "plain" inside cards. */
  variant?: "dashed" | "plain";
  className?: string;
}

export function EmptyState({ icon: Icon, title, description, children, variant = "dashed", className }: EmptyStateProps) {
  return (
    <div
      className={cn(
        "flex animate-fade-in flex-col items-center justify-center px-6 py-14 text-center",
        variant === "dashed" && "rounded-xl border border-dashed border-border bg-card/40",
        className,
      )}
    >
      {Icon ? (
        <div className="mb-4 flex size-11 items-center justify-center rounded-xl border border-border bg-surface-2 text-muted-foreground shadow-sm">
          <Icon className="size-5" aria-hidden />
        </div>
      ) : null}
      <h3 className="text-sm font-semibold text-foreground">{title}</h3>
      {description ? <p className="mt-1.5 max-w-sm text-sm text-muted-foreground">{description}</p> : null}
      {children ? <div className="mt-5 flex flex-wrap items-center justify-center gap-2">{children}</div> : null}
    </div>
  );
}
