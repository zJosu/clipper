/**
 * Clipper logo artwork (pure data, no React): four variants drawn on a 32×32 grid, rendered either as a React
 * tree (logo.tsx) or as an SVG string (favicon data URL, static icon). Every glyph is built from "fg" (solid),
 * "soft" (60 % fg) and "cut" (knocked out of an fg shape) parts so each variant has three renderings:
 *
 *   tile   violet gradient rounded square with a white glyph (default; app icon / favicon / sidebar)
 *   glyph  the glyph alone in `currentColor` (monochrome, transparent background)
 *   mono   a `currentColor` tile with the glyph knocked out (monochrome stamp)
 */

export const LOGO_VARIANTS = ["a", "b", "c", "d"] as const;
export type LogoVariantId = (typeof LOGO_VARIANTS)[number];
export type LogoMode = "tile" | "glyph" | "mono";

export const DEFAULT_LOGO_VARIANT: LogoVariantId = "a";

export const LOGO_META: Record<LogoVariantId, { name: string; description: string }> = {
  a: { name: "Cut", description: "Scissors cutting a vertical 9:16 card" },
  b: { name: "Monogram", description: "A “C” wrapped around a play button" },
  c: { name: "Reframe", description: "A vertical frame cut out of a widescreen one, with a spark" },
  d: { name: "Clip frame", description: "A paperclip folded into a video frame" },
};

export function isLogoVariant(v: unknown): v is LogoVariantId {
  return typeof v === "string" && (LOGO_VARIANTS as readonly string[]).includes(v);
}

/** Unknown / legacy values fall back to the default variant. */
export function normalizeLogoVariant(v: string | null | undefined): LogoVariantId {
  return isLogoVariant(v) ? v : DEFAULT_LOGO_VARIANT;
}

// --------------------------------------------------------------------------- glyph data
type Paint = "fg" | "soft" | "cut";
interface Part {
  tag: "path" | "rect" | "circle";
  paint: Paint;
  /** filled shape (default) or stroked line */
  stroke?: number;
  attrs: Record<string, string | number>;
}

const PLAY = "M14.5 12.2v7.6a.8.8 0 0 0 1.2.7l6.3-3.8a.8.8 0 0 0 0-1.4l-6.3-3.8a.8.8 0 0 0-1.2.7z";

const GLYPHS: Record<LogoVariantId, readonly Part[]> = {
  // a — Cut: a solid 9:16 card with scissors knocked out of it
  a: [
    { tag: "rect", paint: "fg", attrs: { x: 8.5, y: 4.5, width: 15, height: 23, rx: 3.5 } },
    { tag: "path", paint: "cut", stroke: 2.3, attrs: { d: "M12.8 8L19.4 18.2M19.2 8L12.6 18.2" } },
    { tag: "circle", paint: "cut", stroke: 1.9, attrs: { cx: 12.2, cy: 21.2, r: 2.2 } },
    { tag: "circle", paint: "cut", stroke: 1.9, attrs: { cx: 19.8, cy: 21.2, r: 2.2 } },
  ],
  // b — Monogram: open "C" with a rounded play triangle in its counter
  b: [
    { tag: "path", paint: "fg", stroke: 3.6, attrs: { d: "M22.5 9.2A9 9 0 1 0 22.5 22.8" } },
    { tag: "path", paint: "fg", attrs: { d: PLAY } },
  ],
  // c — Reframe: widescreen frame (soft) with a vertical card cut out of its middle, plus a spark
  c: [
    {
      tag: "path",
      paint: "soft",
      stroke: 2,
      attrs: {
        d: "M10.5 9.5H6.5a2.5 2.5 0 0 0-2.5 2.5v8a2.5 2.5 0 0 0 2.5 2.5h4M21.5 9.5h4a2.5 2.5 0 0 1 2.5 2.5v8a2.5 2.5 0 0 1-2.5 2.5h-4",
      },
    },
    { tag: "rect", paint: "fg", attrs: { x: 12, y: 5, width: 8, height: 22, rx: 2 } },
    { tag: "path", paint: "fg", attrs: { d: "M25 2.8l1 2.6 2.6 1-2.6 1-1 2.6-1-2.6-2.6-1 2.6-1z" } },
  ],
  // d — Clip frame: one paperclip stroke that folds into a frame, with a play triangle inside
  d: [
    {
      tag: "path",
      paint: "fg",
      stroke: 2.3,
      attrs: {
        d: "M11 27H10a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v12.5a2.5 2.5 0 0 1-2.5 2.5h-9a2.5 2.5 0 0 1-2.5-2.5V11",
      },
    },
    {
      tag: "path",
      paint: "fg",
      attrs: { d: "M15.2 11.3v6.4a.65.65 0 0 0 1 .55l5.1-3.2a.65.65 0 0 0 0-1.1l-5.1-3.2a.65.65 0 0 0-1 .55z" },
    },
  ],
};

// --------------------------------------------------------------------------- tree builder
/** Minimal SVG element tree with SVG (kebab-case) attribute names. */
export interface SvgNode {
  tag: string;
  attrs: Record<string, string | number>;
  children?: SvgNode[];
}

export const TILE_GRADIENT = { from: "#a78bfa", to: "#6d28d9" } as const;

function partNode(part: Part, color: string, cutColor: string): SvgNode {
  const paint = part.paint === "cut" ? cutColor : color;
  const attrs: Record<string, string | number> = { ...part.attrs };
  if (part.stroke !== undefined) {
    attrs.fill = "none";
    attrs.stroke = paint;
    attrs["stroke-width"] = part.stroke;
    attrs["stroke-linecap"] = "round";
    attrs["stroke-linejoin"] = "round";
  } else {
    attrs.fill = paint;
  }
  if (part.paint === "soft") attrs.opacity = 0.6;
  return { tag: part.tag, attrs };
}

/**
 * Build the SVG tree of a variant. `idPrefix` must be unique per document (gradient/mask ids).
 * Returns the <svg> root with viewBox 0 0 32 32 and no width/height (callers size it).
 */
export function buildLogoTree(variant: LogoVariantId, mode: LogoMode, idPrefix: string): SvgNode {
  const parts = GLYPHS[variant];
  const maskId = `${idPrefix}-m`;
  const gradId = `${idPrefix}-g`;
  // Glyph mask: white = glyph visible. In "mono" the mask is inverted (glyph = hole in the tile).
  const on = mode === "mono" ? "#000" : "#fff";
  const off = mode === "mono" ? "#fff" : "#000";
  const mask: SvgNode = {
    tag: "mask",
    attrs: { id: maskId, maskUnits: "userSpaceOnUse", x: 0, y: 0, width: 32, height: 32 },
    children: [
      { tag: "rect", attrs: { width: 32, height: 32, fill: off } },
      ...parts.map((p) => partNode(p, on, off)),
    ],
  };
  const defs: SvgNode = { tag: "defs", attrs: {}, children: [mask] };
  const children: SvgNode[] = [defs];

  if (mode === "tile") {
    defs.children!.push({
      tag: "linearGradient",
      attrs: { id: gradId, x1: 0, y1: 0, x2: 1, y2: 1 },
      children: [
        { tag: "stop", attrs: { offset: 0, "stop-color": TILE_GRADIENT.from } },
        { tag: "stop", attrs: { offset: 1, "stop-color": TILE_GRADIENT.to } },
      ],
    });
    children.push(
      { tag: "rect", attrs: { width: 32, height: 32, rx: 8, fill: `url(#${gradId})` } },
      {
        tag: "rect",
        attrs: { x: 0.5, y: 0.5, width: 31, height: 31, rx: 7.5, fill: "none", stroke: "#fff", "stroke-opacity": 0.16 },
      },
      { tag: "rect", attrs: { width: 32, height: 32, fill: "#fff", mask: `url(#${maskId})` } },
    );
  } else if (mode === "mono") {
    children.push({ tag: "rect", attrs: { width: 32, height: 32, rx: 8, fill: "currentColor", mask: `url(#${maskId})` } });
  } else {
    children.push({ tag: "rect", attrs: { width: 32, height: 32, fill: "currentColor", mask: `url(#${maskId})` } });
  }
  return { tag: "svg", attrs: { xmlns: "http://www.w3.org/2000/svg", viewBox: "0 0 32 32" }, children };
}

function escapeAttr(v: string | number): string {
  return String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

export function serializeSvg(node: SvgNode): string {
  const attrs = Object.entries(node.attrs)
    .map(([k, v]) => ` ${k}="${escapeAttr(v)}"`)
    .join("");
  const inner = (node.children ?? []).map(serializeSvg).join("");
  return inner ? `<${node.tag}${attrs}>${inner}</${node.tag}>` : `<${node.tag}${attrs}/>`;
}

/** Standalone SVG markup of a variant (favicon, downloads). */
export function logoSvgMarkup(variant: LogoVariantId, mode: LogoMode = "tile"): string {
  return serializeSvg(buildLogoTree(variant, mode, `clipper-${variant}`));
}

/** `data:` URL usable as `<link rel="icon">` href. */
export function logoDataUrl(variant: LogoVariantId, mode: LogoMode = "tile"): string {
  return `data:image/svg+xml,${encodeURIComponent(logoSvgMarkup(variant, mode))}`;
}
