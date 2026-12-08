"use client";

import { AlertTriangle, RotateCw, SearchX, ServerCrash } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { API_BASE_URL, toErrorInfo } from "@/lib/api/client";
import { cn } from "@/lib/utils";

export interface ErrorStateProps {
  error: unknown;
  /** Overrides the default title derived from the error code. */
  title?: ReactNode;
  onRetry?: () => void;
  /** Disable the retry button while a refetch is in flight. */
  retrying?: boolean;
  /** Extra recovery actions. */
  children?: ReactNode;
  /** Inline banner instead of a centered block. */
  compact?: boolean;
  className?: string;
}

function describe(code: string, message: string): { title: string; description: string; Icon: typeof AlertTriangle } {
  if (code === "network_error") {
    return {
      title: "Backend not reachable",
      description: `ClipStudio can't reach the local backend at ${API_BASE_URL}. Make sure it is running, then retry.`,
      Icon: ServerCrash,
    };
  }
  if (code === "not_found") return { title: "Not found", description: message, Icon: SearchX };
  return { title: "Something went wrong", description: message, Icon: AlertTriangle };
}

/** Renders an ApiError (code + message) with a retry action. */
export function ErrorState({ error, title, onRetry, retrying, children, compact, className }: ErrorStateProps) {
  const info = toErrorInfo(error);
  const d = describe(String(info.code), info.message);
  const Icon = d.Icon;

  if (compact) {
    return (
      <div
        role="alert"
        className={cn(
          "flex items-start gap-3 rounded-lg border border-destructive/25 bg-destructive/8 px-3.5 py-3 text-sm",
          className,
        )}
      >
        <Icon className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="font-medium text-foreground">{title ?? d.title}</p>
          <p className="mt-0.5 break-words text-muted-foreground">{d.description}</p>
        </div>
        {onRetry || children ? (
          <div className="flex shrink-0 items-center gap-2">
            {children}
            {onRetry ? (
              <Button size="sm" variant="outline" onClick={onRetry} disabled={retrying}>
                <RotateCw className={cn(retrying && "animate-spin")} aria-hidden />
                Retry
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div
      role="alert"
      className={cn(
        "flex animate-fade-in flex-col items-center justify-center rounded-xl border border-border bg-card/40 px-6 py-14 text-center",
        className,
      )}
    >
      <div className="mb-4 flex size-11 items-center justify-center rounded-xl border border-destructive/25 bg-destructive/10 text-destructive">
        <Icon className="size-5" aria-hidden />
      </div>
      <h3 className="text-sm font-semibold text-foreground">{title ?? d.title}</h3>
      <p className="mt-1.5 max-w-md text-sm break-words text-muted-foreground">{d.description}</p>
      <code className="mt-3 rounded-md border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
        {String(info.code)}
      </code>
      {onRetry || children ? (
        <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
          {onRetry ? (
            <Button variant="outline" onClick={onRetry} disabled={retrying}>
              <RotateCw className={cn(retrying && "animate-spin")} aria-hidden />
              Retry
            </Button>
          ) : null}
          {children}
        </div>
      ) : null}
    </div>
  );
}
