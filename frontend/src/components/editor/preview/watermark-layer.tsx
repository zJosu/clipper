"use client";

import { watermarkRect } from "@/components/templates/template-model";
import { mediaUrl } from "@/lib/api/client";
import { useAssets, useTemplate } from "@/lib/api/hooks";

import { useDraft } from "../editor-context";

/**
 * The brand watermark of the clip's template (`clip.template_id`), drawn on top of subtitles and texts exactly
 * where FFmpeg burns it (`rendering.watermark_box`: width = scale·W, margin = margin·W, aspect kept), so the live
 * preview matches the rendered one. Intro/outro bumpers are export-only and not shown here.
 */
export function WatermarkLayer({ frameW, frameH }: { frameW: number; frameH: number }) {
  const draft = useDraft();
  const template = useTemplate(draft.template_id ?? null);
  const watermark = template.data?.watermark ?? null;
  const assets = useAssets({ enabled: !!watermark });
  const asset = watermark ? assets.data?.find((a) => a.id === watermark.asset_id) : undefined;
  if (!watermark || !asset || asset.kind !== "image") return null;
  const aspect = asset.width && asset.height ? asset.width / asset.height : 1;
  const rect = watermarkRect(watermark, aspect, frameW, frameH);
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={mediaUrl(asset.url)}
      alt=""
      aria-hidden
      draggable={false}
      data-watermark-layer=""
      className="pointer-events-none absolute z-10 object-fill select-none"
      style={{ ...rect, opacity: watermark.opacity }}
    />
  );
}
