"use client";

/**
 * Applies the logo chosen in Settings (AppSettings.logo_variant) app-wide:
 * - `<html data-logo>` selects the visible mark (CSS in globals.css), mirrored in localStorage for first paint;
 * - the favicon is swapped client-side to a data URL of the chosen variant.
 */
import { useCallback, useEffect, useSyncExternalStore } from "react";

import { useSettings } from "@/lib/api/hooks";
import { LOGO_STORAGE_KEY } from "@/lib/preferences-script";

import { DEFAULT_LOGO_VARIANT, logoDataUrl, normalizeLogoVariant, type LogoVariantId } from "./logo-art";

const ICON_ATTR = "data-clipper-icon";

function subscribe(callback: () => void): () => void {
  const observer = new MutationObserver(callback);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-logo"] });
  return () => observer.disconnect();
}
const getVariant = (): LogoVariantId => normalizeLogoVariant(document.documentElement.getAttribute("data-logo"));
const getServerVariant = (): LogoVariantId => DEFAULT_LOGO_VARIANT;

/** Point every `<link rel="icon">` at the chosen variant (and add our own link, last, which browsers prefer). */
export function applyFavicon(variant: LogoVariantId): void {
  const href = logoDataUrl(variant);
  let own = document.head.querySelector<HTMLLinkElement>(`link[${ICON_ATTR}]`);
  if (!own) {
    own = document.createElement("link");
    own.rel = "icon";
    own.type = "image/svg+xml";
    own.setAttribute(ICON_ATTR, "");
    document.head.appendChild(own);
  } else if (own !== document.head.lastElementChild) {
    document.head.appendChild(own); // keep it last: links added later by navigation would otherwise win
  }
  if (own.getAttribute("href") !== href) own.setAttribute("href", href);
}

/** Show `variant` everywhere right away (before the settings round-trip completes). */
export function applyLogoVariant(variant: LogoVariantId): void {
  document.documentElement.setAttribute("data-logo", variant);
  try {
    localStorage.setItem(LOGO_STORAGE_KEY, variant);
  } catch {
    /* storage unavailable: the attribute still applies for this page */
  }
  applyFavicon(variant);
}

/** Currently displayed logo variant (reactive). */
export function useLogoVariant(): { variant: LogoVariantId; preview: (v: LogoVariantId) => void } {
  const variant = useSyncExternalStore(subscribe, getVariant, getServerVariant);
  const preview = useCallback((v: LogoVariantId) => applyLogoVariant(v), []);
  return { variant, preview };
}

/** Mount once (app shell): keeps the displayed logo and favicon in sync with AppSettings.logo_variant. */
export function BrandSync() {
  const { data: settings } = useSettings();
  const variant = useSyncExternalStore(subscribe, getVariant, getServerVariant);
  const saved = settings ? normalizeLogoVariant(settings.logo_variant) : null;

  useEffect(() => {
    if (saved && saved !== getVariant()) applyLogoVariant(saved);
  }, [saved]);

  useEffect(() => {
    applyFavicon(variant);
  }, [variant]);

  return null;
}
