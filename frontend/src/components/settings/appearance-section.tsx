"use client";

import { Check, Moon, Sun } from "lucide-react";
import { toast } from "sonner";

import { applyLogoVariant, useLogoVariant } from "@/components/brand/brand-sync";
import { LOGO_META, LOGO_VARIANTS, LogoMark, Wordmark, type LogoVariantId } from "@/components/brand/logo";
import { normalizeLogoVariant } from "@/components/brand/logo-art";
import { useUpdateSettings } from "@/lib/api/hooks";
import type { AppSettings } from "@/lib/api/types";
import { useTheme } from "@/lib/preferences";
import { cn } from "@/lib/utils";

/**
 * Logo variant picker (each variant at favicon 16 px, navigation 28 px and large sizes) and theme.
 * The logo is saved right away (PUT /api/settings with only `logo_variant` changed) and applied app-wide.
 */
export function AppearancePanel({
  server,
  onSaved,
}: {
  /** settings as stored on the server (the pending draft is not sent) */
  server: AppSettings;
  /** called with the stored variant so a pending draft can follow it */
  onSaved: (variant: LogoVariantId) => void;
}) {
  const { theme, setTheme } = useTheme();
  const { variant: shown } = useLogoVariant();
  const update = useUpdateSettings({ silent: true });
  const saved = normalizeLogoVariant(server.logo_variant);

  const choose = (v: LogoVariantId) => {
    if (v === saved && v === shown) return;
    applyLogoVariant(v);
    update.mutate(
      { ...server, logo_variant: v },
      {
        onSuccess: () => onSaved(v),
        onError: (err) => {
          applyLogoVariant(saved);
          toast.error("Couldn't save the logo", { description: err.message });
        },
      },
    );
  };

  return (
    <div className="space-y-6">
      <div className="space-y-3">
        <div>
          <p className="text-sm font-medium" id="logo-picker-label">
            Logo
          </p>
          <p className="text-xs text-muted-foreground">Shown in the navigation and browser tab.</p>
        </div>
        <div role="radiogroup" aria-labelledby="logo-picker-label" className="grid gap-3 sm:grid-cols-2">
          {LOGO_VARIANTS.map((v) => {
            const selected = shown === v;
            return (
              <button
                key={v}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={update.isPending}
                onClick={() => choose(v)}
                onKeyDown={(e) => {
                  const i = LOGO_VARIANTS.indexOf(v);
                  let next: number | null = null;
                  if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (i + 1) % LOGO_VARIANTS.length;
                  if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = (i - 1 + LOGO_VARIANTS.length) % LOGO_VARIANTS.length;
                  if (next === null) return;
                  e.preventDefault();
                  const target = e.currentTarget.parentElement?.children[next] as HTMLElement | undefined;
                  target?.focus();
                  choose(LOGO_VARIANTS[next]);
                }}
                tabIndex={selected ? 0 : -1}
                className={cn(
                  "relative flex flex-col gap-3 rounded-xl border p-3 text-left transition-[border-color,background-color] duration-150 outline-none",
                  "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-wait",
                  selected ? "border-primary/60 bg-primary/[0.06] ring-1 ring-primary/20" : "border-border bg-surface-2/30 hover:border-foreground/15",
                )}
              >
                {selected ? <Check className="absolute top-2.5 right-2.5 size-4 text-primary" aria-hidden /> : null}
                <div className="flex items-end gap-4">
                  <LogoMark variant={v} size={56} />
                  <div className="flex items-end gap-3 pb-0.5">
                    <span className="flex flex-col items-center gap-1">
                      <LogoMark variant={v} size={28} />
                      <span className="text-[10px] text-muted-foreground tabular-nums">28</span>
                    </span>
                    <span className="flex flex-col items-center gap-1">
                      <LogoMark variant={v} size={16} />
                      <span className="text-[10px] text-muted-foreground tabular-nums">16</span>
                    </span>
                    <span className="flex flex-col items-center gap-1">
                      <LogoMark variant={v} size={16} mode="glyph" className="text-foreground" />
                      <span className="text-[10px] text-muted-foreground">mono</span>
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-2 rounded-lg border border-border bg-card px-2.5 py-2">
                  <LogoMark variant={v} size={28} />
                  <Wordmark />
                </div>
                <div>
                  <p className="text-[13px] font-medium">{LOGO_META[v].name}</p>
                  <p className="text-[11px] text-muted-foreground">{LOGO_META[v].description}</p>
                </div>
              </button>
            );
          })}
        </div>
        {update.isPending ? <p className="text-[11px] text-muted-foreground">Saving…</p> : null}
      </div>

      <div className="flex flex-col gap-2 border-t border-border pt-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="text-sm font-medium" id="theme-label">
            Theme
          </p>
          <p className="text-xs text-muted-foreground">Saved in this browser. The clip editor always uses dark mode.</p>
        </div>
        <div role="radiogroup" aria-labelledby="theme-label" className="inline-flex rounded-lg border border-border bg-surface-2/40 p-0.5">
          {(
            [
              { value: "dark", label: "Dark", Icon: Moon },
              { value: "light", label: "Light", Icon: Sun },
            ] as const
          ).map(({ value, label, Icon }) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={theme === value}
              onClick={() => setTheme(value)}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
                theme === value ? "bg-primary-solid text-primary-foreground" : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Icon className="size-3.5" aria-hidden />
              {label}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
