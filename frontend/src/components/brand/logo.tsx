import { createElement, useId, type ReactNode } from "react";

import { cn } from "@/lib/utils";

import {
  buildLogoTree,
  LOGO_META,
  LOGO_VARIANTS,
  type LogoMode,
  type LogoVariantId,
  type SvgNode,
} from "./logo-art";

export { LOGO_META, LOGO_VARIANTS, type LogoMode, type LogoVariantId } from "./logo-art";

const camel = (k: string) => k.replace(/-([a-z])/g, (_m, c: string) => c.toUpperCase());

function renderNode(node: SvgNode, key?: number): ReactNode {
  const props: Record<string, string | number> = {};
  for (const [k, v] of Object.entries(node.attrs)) props[camel(k)] = v;
  return createElement(node.tag, { ...props, key }, ...(node.children ?? []).map((c, i) => renderNode(c, i)));
}

export interface LogoMarkProps {
  variant: LogoVariantId;
  mode?: LogoMode;
  /** px; also settable through className (size-*) */
  size?: number;
  className?: string;
  /** accessible name; omit for decorative use (aria-hidden) */
  title?: string;
}

/** The Clipper mark of one variant (see logo-art.ts for the artwork). */
export function LogoMark({ variant, mode = "tile", size, className, title }: LogoMarkProps) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const tree = buildLogoTree(variant, mode, `lg${uid}${variant}`);
  const props: Record<string, string | number> = {};
  for (const [k, v] of Object.entries(tree.attrs)) if (k !== "xmlns") props[camel(k)] = v;
  return (
    <svg
      {...props}
      width={size}
      height={size}
      className={cn("shrink-0", size === undefined && "size-8", className)}
      role={title ? "img" : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      {(tree.children ?? []).map((c, i) => renderNode(c, i))}
    </svg>
  );
}

/** "Clipper" wordmark set in the app font (Inter), tightened for display sizes. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "text-[17px] leading-none font-semibold tracking-[-0.025em] whitespace-nowrap text-foreground",
        className,
      )}
    >
      Clipper
    </span>
  );
}

/**
 * The logo currently chosen in Settings → Appearance. All variants are rendered and CSS shows the one matching
 * `<html data-logo>` (set before first paint from localStorage, then synced from AppSettings.logo_variant), so the
 * correct mark appears without a hydration flash.
 */
export function CurrentLogoMark({ size = 28, className }: { size?: number; className?: string }) {
  return (
    <>
      {LOGO_VARIANTS.map((v) => (
        <span key={v} className={cn("clipper-logo shrink-0", className)} data-variant={v}>
          <LogoMark variant={v} size={size} />
        </span>
      ))}
    </>
  );
}

/** Mark + wordmark (sidebar, mobile header). */
export function Logo({ className, collapsedHidden }: { className?: string; collapsedHidden?: string }) {
  return (
    <span className={cn("flex items-center gap-2.5", className)}>
      <CurrentLogoMark size={28} />
      <Wordmark className={collapsedHidden} />
    </span>
  );
}

export function logoName(v: LogoVariantId): string {
  return LOGO_META[v].name;
}
