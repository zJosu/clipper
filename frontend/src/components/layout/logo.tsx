import { useId } from "react";

import { cn } from "@/lib/utils";

/** ClipStudio AI mark: violet rounded square with a vertical clip frame and a play glyph. */
export function LogoMark({ className }: { className?: string }) {
  const gid = useId();
  return (
    <svg viewBox="0 0 32 32" className={cn("size-8 shrink-0", className)} aria-hidden focusable="false">
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#a78bfa" />
          <stop offset="1" stopColor="#7c3aed" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="9" fill={`url(#${gid})`} />
      <rect x="0.5" y="0.5" width="31" height="31" rx="8.5" fill="none" stroke="white" strokeOpacity="0.18" />
      <rect x="10" y="6" width="12" height="20" rx="3.2" fill="none" stroke="white" strokeWidth="2" />
      <path d="M14.3 12.6v6.8a.7.7 0 0 0 1.07.6l5.2-3.4a.7.7 0 0 0 0-1.2l-5.2-3.4a.7.7 0 0 0-1.07.6z" fill="white" />
    </svg>
  );
}

export function Logo({ className, collapsedHidden }: { className?: string; collapsedHidden?: string }) {
  return (
    <span className={cn("flex items-center gap-2.5", className)}>
      <LogoMark />
      <span className={cn("text-[15px] font-semibold tracking-tight whitespace-nowrap text-foreground", collapsedHidden)}>
        ClipStudio <span className="text-primary">AI</span>
      </span>
    </span>
  );
}
