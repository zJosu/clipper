"use client";

import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";

/** Copies `text` to the clipboard and shows a check for 1.5 s. */
export function CopyButton({
  text,
  label,
  size = "icon-xs",
  variant = "ghost",
  className,
}: {
  text: string;
  /** Visible label; omit for an icon-only button. */
  label?: string;
  size?: "icon-xs" | "icon-sm" | "sm" | "xs";
  variant?: "ghost" | "outline" | "secondary";
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(t);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      toast.error("Couldn't access the clipboard");
    }
  };

  const Icon = copied ? Check : Copy;
  return (
    <Button
      type="button"
      variant={variant}
      size={label ? (size.startsWith("icon") ? "sm" : size) : size}
      onClick={() => void copy()}
      aria-label={label ? undefined : copied ? "Copied" : "Copy to clipboard"}
      className={className}
    >
      <Icon className={copied ? "text-success" : undefined} aria-hidden />
      {label ? (copied ? "Copied" : label) : null}
    </Button>
  );
}

/** Monospace command line with a copy button (install instructions). */
export function CommandSnippet({ command }: { command: string }) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-border bg-background/70 py-1 pr-1 pl-3 font-mono text-xs">
      <span className="text-muted-foreground select-none">$</span>
      <code className="min-w-0 flex-1 truncate text-foreground">{command}</code>
      <CopyButton text={command} />
    </div>
  );
}
