"use client";

import { useMemo } from "react";

import { mediaUrl } from "@/lib/api/client";
import type { FontInfo } from "@/lib/api/types";
import { fontFaceCss } from "@/lib/subtitle-render";

/** @font-face rules for the backend's subtitle fonts (the same static files libass burns with). */
export function SubtitleFontFaces({ fonts }: { fonts: FontInfo[] }) {
  const css = useMemo(() => fontFaceCss(fonts, (p) => mediaUrl(p)), [fonts]);
  if (!css) return null;
  return <style data-clipstudio-fonts="">{css}</style>;
}
