import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** Keyboard key hint, e.g. <Kbd>⌘</Kbd><Kbd>K</Kbd>. */
export function Kbd({ className, ...props }: ComponentProps<"kbd">) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded-[5px] border border-border bg-muted px-1 font-mono text-[10.5px] font-medium text-muted-foreground shadow-[inset_0_-1px_0_0_var(--border)]",
        className,
      )}
      {...props}
    />
  );
}
