import type { ComponentProps } from "react";

import { formatTimestamp, type TimestampOptions } from "@/lib/format";
import { cn } from "@/lib/utils";

export interface TimestampProps extends Omit<ComponentProps<"span">, "children">, TimestampOptions {
  seconds: number | null | undefined;
  /** Optional end time → renders "start – end". */
  end?: number | null;
}

/** Monospace, tabular timestamp ("03:21.4", "1:03:21"); with `end` renders a range. */
export function Timestamp({ seconds, end, decimals, forceDecimals, className, ...props }: TimestampProps) {
  const opts = { decimals, forceDecimals };
  return (
    <span className={cn("font-mono text-xs tabular-nums tracking-tight", className)} {...props}>
      {formatTimestamp(seconds, opts)}
      {end !== undefined && end !== null ? (
        <>
          <span className="px-1 text-muted-foreground/70">–</span>
          {formatTimestamp(end, opts)}
        </>
      ) : null}
    </span>
  );
}
