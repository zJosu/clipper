"use client";

import { Clapperboard, Film, ImageIcon } from "lucide-react";
import { Fragment, useMemo, useState, type CSSProperties } from "react";

import { mediaUrl } from "@/lib/api/client";
import type { AssetRead, FontInfo, OverlayStyle, TemplateWrite } from "@/lib/api/types";
import {
  cssFontStack,
  fontFaceCss,
  hexToRgba,
  libassEmScale,
  resolveFontFace,
  subtitleCss,
  subtitleMetrics,
} from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

import { watermarkRect } from "./template-model";

const OUT_W = 1080;
const OUT_H = 1920;
const SAMPLE_HOOK = "This changes *everything*";
const SAMPLE_CUE = { id: 1, start: 0, end: 2, text: "Your subtitles look like this", words: [] };

/** Inline @font-face rules for the backend subtitle fonts (shared by previews on a page). */
export function TemplateFontFaces({ fonts }: { fonts: FontInfo[] }) {
  const css = useMemo(() => fontFaceCss(fonts, (p) => mediaUrl(p)), [fonts]);
  return css ? <style data-clipper-template-fonts="">{css}</style> : null;
}

function hookCss(style: OverlayStyle, k: number, fonts: FontInfo[]): { box: CSSProperties; text: CSSProperties } {
  const size = style.font_size * k * libassEmScale(style.font_family);
  const weight = resolveFontFace(style.font_family, style.font_weight, fonts).weight;
  const text: CSSProperties = {
    fontFamily: cssFontStack(style.font_family),
    fontWeight: weight,
    fontSize: size,
    lineHeight: 1.15,
    color: style.text_color,
    textTransform: style.uppercase ? "uppercase" : undefined,
    textAlign: style.align,
  };
  if (style.box_color) {
    text.backgroundColor = hexToRgba(style.box_color, style.box_opacity);
    text.padding = `${Math.max(2, size * 0.18)}px ${Math.max(3, size * 0.3)}px`;
    text.boxDecorationBreak = "clone";
    text.WebkitBoxDecorationBreak = "clone";
  } else if (style.outline_width > 0) {
    text.WebkitTextStroke = `${style.outline_width * k * 2}px ${style.outline_color}`;
    text.paintOrder = "stroke fill";
  }
  if (style.shadow_depth > 0 && !style.box_color) {
    const d = style.shadow_depth * k;
    text.filter = `drop-shadow(${d}px ${d}px 0 rgba(0,0,0,0.6))`;
  }
  const box: CSSProperties = {
    position: "absolute",
    left: "50%",
    top: "20%",
    width: `${style.max_width * 100}%`,
    transform: "translate(-50%, -50%)",
    textAlign: style.align,
    textWrap: "balance",
  };
  return { box, text };
}

/**
 * Approximate 9:16 mock of a template (hook text, subtitle sample, watermark). The final render is done by FFmpeg;
 * fonts, sizes and safe-zone clamping follow the same rules as the editor's live preview.
 */
export function TemplatePreview({
  template,
  assets,
  fonts,
  width = 240,
  className,
}: {
  template: TemplateWrite;
  assets: AssetRead[];
  fonts: FontInfo[];
  width?: number;
  className?: string;
}) {
  const height = (width * OUT_H) / OUT_W;
  const k = width / OUT_W;
  const sub = template.subtitle_style;
  const track = useMemo(
    () => ({ language: null, translated_from: null, edited: false, cues: [SAMPLE_CUE] }),
    [],
  );
  const metrics = subtitleMetrics(sub, track, OUT_W, OUT_H, width, height);
  const subWeight = resolveFontFace(sub.font_family, sub.font_weight, fonts).weight;
  const subStyle = subtitleCss(sub, metrics, subWeight);
  const hook = hookCss(template.hook_style, k, fonts);
  const wmAsset = template.watermark ? assets.find((a) => a.id === template.watermark?.asset_id) : undefined;
  const [aspect, setAspect] = useState<number | null>(null);
  const wmAspect = aspect ?? (wmAsset?.width && wmAsset.height ? wmAsset.width / wmAsset.height : 1);
  const wmRect = template.watermark ? watermarkRect(template.watermark, wmAspect, width, height) : null;
  const words = SAMPLE_CUE.text.split(" ");
  const highlighted = 2;

  const hookRuns = SAMPLE_HOOK.split(/(\*[^*]+\*)/).filter(Boolean);

  return (
    <div className={cn("space-y-2", className)}>
      <div
        className="relative overflow-hidden rounded-xl border border-border bg-[linear-gradient(160deg,#3b3355_0%,#1f2937_45%,#0f172a_100%)] shadow-lg"
        style={{ width, height }}
        role="img"
        aria-label={`Preview of the ${template.name || "template"} style`}
      >
        {/* neutral stand-in for the video */}
        <div className="absolute inset-0 flex items-center justify-center" aria-hidden>
          <Clapperboard className="size-10 text-white/10" />
        </div>
        {/* hook */}
        <div style={hook.box} aria-hidden>
          <span style={hook.text}>
            {hookRuns.map((r, i) =>
              r.startsWith("*") ? (
                <span key={i} style={{ color: template.hook_style.accent_color }}>
                  {r.slice(1, -1)}
                </span>
              ) : (
                <Fragment key={i}>{r}</Fragment>
              ),
            )}
          </span>
        </div>
        {/* subtitle */}
        <div style={subStyle.container} aria-hidden>
          <span style={{ ...subStyle.text, textTransform: sub.uppercase ? "uppercase" : undefined }}>
            {words.map((w, i) => (
              <Fragment key={i}>
                {i > 0 ? " " : null}
                <span style={i === highlighted ? subStyle.activeWord : undefined}>{w}</span>
              </Fragment>
            ))}
          </span>
        </div>
        {/* watermark */}
        {template.watermark && wmRect ? (
          wmAsset && wmAsset.kind === "image" ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={mediaUrl(wmAsset.url)}
              alt=""
              onLoad={(e) => {
                const img = e.currentTarget;
                if (img.naturalWidth && img.naturalHeight) setAspect(img.naturalWidth / img.naturalHeight);
              }}
              className="absolute object-contain"
              style={{ ...wmRect, opacity: template.watermark.opacity }}
            />
          ) : (
            <div
              className="absolute rounded border border-dashed border-white/40"
              style={{ ...wmRect, opacity: template.watermark.opacity }}
            />
          )
        ) : null}
      </div>
      {template.intro || template.outro ? (
        <div className="flex flex-wrap gap-1.5 text-[11px] text-muted-foreground">
          {(["intro", "outro"] as const).map((key) => {
            const b = template[key];
            if (!b) return null;
            const a = assets.find((x) => x.id === b.asset_id);
            return (
              <span key={key} className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5">
                {a?.kind === "video" ? <Film className="size-3" aria-hidden /> : <ImageIcon className="size-3" aria-hidden />}
                {key === "intro" ? "Intro" : "Outro"}{" "}
                {a?.kind === "video" && a.duration ? `${a.duration.toFixed(1)}s` : `${b.duration.toFixed(1)}s`}
              </span>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
