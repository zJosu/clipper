/**
 * On-screen text (overlay) layout — EXACTLY the manual wrapping of backend `subtitles.layout_overlay`
 * (ARCHITECTURE §16.5). The ASS uses `\an5\pos(x·W, y·H)` with lines broken by `\N` (`\q2`, no libass wrapping),
 * so the live preview must break the lines at the same places.
 *
 * 1. uppercase (when the style says so), 2. `*accent*` markers removed (they never count), 3. paragraphs split on
 * `\n`, 4. words = runs of non-whitespace, 5. greedy fill: a word joins the line when
 * `line + space + word ≤ max_width·W`, estimated with per-character-class average advances of the font
 * (`OVERLAY_FONT_METRICS`, fraction of the ASS font size); otherwise it starts a new line. A word wider than the
 * limit stays alone on its line. Shared cases: backend/tests/fixtures/overlay_wrap_cases.json.
 */
import type { OverlayStyle } from "@/lib/api/types";

export type CharClass = "space" | "upper" | "lower" | "digit" | "punct";
export type ClassWidths = Readonly<Record<CharClass, number>>;

/** Average advance per character class (fraction of the ASS font size), measured from backend/assets/fonts. */
export const OVERLAY_FONT_METRICS: Readonly<Record<string, Readonly<Record<number, ClassWidths>>>> = {
  Anton: { 400: { space: 0.1352, upper: 0.2618, lower: 0.2565, digit: 0.2756, punct: 0.1683 } },
  "Bebas Neue": { 400: { space: 0.1231, upper: 0.2935, lower: 0.2935, digit: 0.3077, punct: 0.1868 } },
  Inter: {
    400: { space: 0.2324, upper: 0.5459, lower: 0.4265, digit: 0.49, punct: 0.2945 },
    500: { space: 0.2203, upper: 0.5501, lower: 0.4336, digit: 0.4978, punct: 0.3053 },
    600: { space: 0.2082, upper: 0.5544, lower: 0.4406, digit: 0.5054, punct: 0.3163 },
    700: { space: 0.1957, upper: 0.5587, lower: 0.4477, digit: 0.5133, punct: 0.3272 },
    800: { space: 0.1808, upper: 0.5638, lower: 0.4564, digit: 0.5228, punct: 0.3405 },
    900: { space: 0.1646, upper: 0.5695, lower: 0.4658, digit: 0.5331, punct: 0.355 },
  },
  Montserrat: {
    400: { space: 0.1677, upper: 0.4471, lower: 0.3564, digit: 0.373, punct: 0.1915 },
    500: { space: 0.1722, upper: 0.4502, lower: 0.3615, digit: 0.3778, punct: 0.1983 },
    600: { space: 0.1767, upper: 0.4537, lower: 0.3674, digit: 0.3838, punct: 0.2065 },
    700: { space: 0.1812, upper: 0.4575, lower: 0.3737, digit: 0.3899, punct: 0.215 },
    800: { space: 0.1863, upper: 0.4617, lower: 0.3805, digit: 0.3968, punct: 0.2247 },
    900: { space: 0.1921, upper: 0.4661, lower: 0.3878, digit: 0.4038, punct: 0.2346 },
  },
  Poppins: {
    400: { space: 0.1515, upper: 0.3477, lower: 0.3141, digit: 0.3298, punct: 0.1866 },
    500: { space: 0.1476, upper: 0.3561, lower: 0.3178, digit: 0.3362, punct: 0.2032 },
    600: { space: 0.1351, upper: 0.3624, lower: 0.3228, digit: 0.3373, punct: 0.2118 },
    700: { space: 0.1203, upper: 0.3696, lower: 0.3285, digit: 0.3386, punct: 0.2216 },
    800: { space: 0.1084, upper: 0.3756, lower: 0.3334, digit: 0.3397, punct: 0.2299 },
    900: { space: 0.0965, upper: 0.3817, lower: 0.3382, digit: 0.3408, punct: 0.2381 },
  },
};
/** Unknown families use this table (libass falls back to a system font). */
export const METRIC_FALLBACK_FAMILY = "Inter";
/** libass line pitch = font size. */
export const OVERLAY_LINE_HEIGHT = 1.0;
/** Box padding (fraction of the font size, min 2 px), as for subtitles. */
export const OVERLAY_BOX_PAD = 0.18;
export const POP_MS = 150;
export const FADE_MS = 250;
export const SLIDE_MS = 250;
export const SLIDE_OUT_MS = 200;
/** slide_up travel at 1080 px width */
export const SLIDE_PX = 40;
export const TYPEWRITER_CHAR_MS = 35;
export const TYPEWRITER_MIN_MS = 300;
export const TYPEWRITER_MAX_MS = 1200;

const familyKey = (family: string): string => family.replace(/\s+/g, "").toLowerCase();

/** Metric class of a character (Unicode general category, like the backend's `char_class`). */
export function charClass(ch: string): CharClass {
  if (/^[\p{Zs}\t]$/u.test(ch)) return "space";
  if (/^\p{Nd}$/u.test(ch)) return "digit";
  if (/^[\p{Lu}\p{Lt}]$/u.test(ch)) return "upper";
  if (/^\p{L}$/u.test(ch)) return "lower";
  return "punct";
}

/** Width table of the nearest weight (ties → heavier) of `family`. */
export function fontMetrics(family: string, weight: number): ClassWidths {
  const key = familyKey(family);
  const entry = Object.entries(OVERLAY_FONT_METRICS).find(([k]) => familyKey(k) === key);
  const table = entry ? entry[1] : OVERLAY_FONT_METRICS[METRIC_FALLBACK_FAMILY];
  let best: number | null = null;
  for (const w of Object.keys(table).map(Number)) {
    if (best === null || Math.abs(w - weight) < Math.abs(best - weight) || (Math.abs(w - weight) === Math.abs(best - weight) && w > best)) {
      best = w;
    }
  }
  return table[best as number];
}

export function textWidth(text: string, metrics: ClassWidths, size: number): number {
  let sum = 0;
  for (const ch of text) sum += metrics[charClass(ch)];
  return sum * size;
}

/** ASS font size of an overlay on an output `width` px wide: max(8, round(font_size·W/1080)). */
export function overlayFontSize(style: Pick<OverlayStyle, "font_size">, width: number): number {
  return Math.max(8, Math.floor((style.font_size * width) / 1080 + 0.5));
}

export interface AccentRunLite {
  text: string;
  accent: boolean;
}

/**
 * `*word*` → accented runs (markers removed); unmatched asterisks stay literal. An accent run neither starts nor
 * ends with whitespace (`5 * 3 = *x*` accents only `x`), like the backend's `\*([^\s*](?:[^*\n]*[^\s*])?)\*`.
 */
export function parseAccentRuns(text: string): AccentRunLite[] {
  const runs: AccentRunLite[] = [];
  const re = /\*([^\s*](?:[^*\n]*[^\s*])?)\*/gu;
  let pos = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > pos) runs.push({ text: text.slice(pos, m.index), accent: false });
    runs.push({ text: m[1], accent: true });
    pos = m.index + m[0].length;
  }
  if (pos < text.length) runs.push({ text: text.slice(pos), accent: false });
  return runs;
}

export interface LayoutChar {
  ch: string;
  accent: boolean;
}

export interface OverlayLine {
  chars: LayoutChar[];
  /** estimated width (output px) */
  width: number;
  text: string;
}

export interface OverlayLayout {
  /** ASS font size (output px) */
  fontSize: number;
  lines: OverlayLine[];
  /** wrap limit (output px) */
  maxWidth: number;
  blockWidth: number;
  blockHeight: number;
}

const isSpace = (ch: string) => /^\s$/u.test(ch);

/** Line layout of an overlay text on an output frame `width` px wide. */
export function layoutOverlay(
  text: string,
  style: Pick<OverlayStyle, "font_size" | "font_family" | "font_weight" | "max_width" | "uppercase">,
  width: number,
): OverlayLayout {
  const size = overlayFontSize(style, width);
  const metrics = fontMetrics(style.font_family, style.font_weight);
  const limit = style.max_width * width;
  const display = style.uppercase ? text.toUpperCase() : text;
  const chars: LayoutChar[] = [];
  for (const run of parseAccentRuns(display)) for (const ch of run.text) chars.push({ ch, accent: run.accent });
  const spaceW = metrics.space * size;
  const paragraphs: LayoutChar[][] = [[]];
  for (const c of chars) {
    if (c.ch === "\n") paragraphs.push([]);
    else paragraphs[paragraphs.length - 1].push(c);
  }
  const lines: OverlayLine[] = [];
  const push = (line: LayoutChar[], w: number) => lines.push({ chars: line, width: w, text: line.map((c) => c.ch).join("") });
  for (const para of paragraphs) {
    const words: LayoutChar[][] = [];
    let cur: LayoutChar[] = [];
    for (const c of para) {
      if (isSpace(c.ch)) {
        if (cur.length) {
          words.push(cur);
          cur = [];
        }
      } else cur.push(c);
    }
    if (cur.length) words.push(cur);
    let line: LayoutChar[] = [];
    let lineW = 0;
    for (const word of words) {
      const ww = textWidth(word.map((c) => c.ch).join(""), metrics, size);
      if (line.length && lineW + spaceW + ww <= limit) {
        // the joining space is accented only when both neighbours are
        const accentSpace = line[line.length - 1].accent && word[0].accent;
        line = [...line, { ch: " ", accent: accentSpace }, ...word];
        lineW += spaceW + ww;
      } else if (line.length) {
        push(line, lineW);
        line = [...word];
        lineW = ww;
      } else {
        line = [...word];
        lineW = ww;
      }
    }
    if (line.length) push(line, lineW);
  }
  const blockWidth = lines.reduce((m, l) => Math.max(m, l.width), 0);
  return { fontSize: size, lines, maxWidth: limit, blockWidth, blockHeight: lines.length * size * OVERLAY_LINE_HEIGHT };
}

// --------------------------------------------------------------------------- animation (ASS tags → state)
export interface OverlayAnimState {
  /** 0–1 */
  opacity: number;
  /** text scale (pop: 0.7 → 1) */
  scale: number;
  /** vertical offset in OUTPUT px (slide_up) */
  dy: number;
  /** number of visible non-space characters (typewriter); Infinity = all */
  visibleChars: number;
}

/** Number of non-space characters of a layout (typewriter reveal count). */
export function visibleCharCount(layout: OverlayLayout): number {
  let n = 0;
  for (const l of layout.lines) for (const c of l.chars) if (!isSpace(c.ch)) n++;
  return n;
}

/**
 * Animation state at output time t of an overlay [start, end] — the same timing as the ASS tags written by
 * `overlay_event` (`\fad`, `\fscx/\fscy` + `\t`, `\move`, per-character `\t` for the typewriter).
 */
export function overlayAnimState(
  ov: { start: number; end: number; animation: string },
  t: number,
  width: number,
  nVisible: number,
): OverlayAnimState {
  const durMs = Math.max(1, Math.round((ov.end - ov.start) * 1000));
  const ms = (t - ov.start) * 1000;
  const toEnd = (ov.end - t) * 1000;
  const half = Math.floor(durMs / 2);
  const fad = (a: number, b: number) => {
    let o = 1;
    if (a > 0 && ms < a) o = Math.min(o, Math.max(0, ms / a));
    if (b > 0 && toEnd < b) o = Math.min(o, Math.max(0, toEnd / b));
    return o;
  };
  const state: OverlayAnimState = { opacity: 1, scale: 1, dy: 0, visibleChars: Number.POSITIVE_INFINITY };
  if (ov.animation === "slide_up") {
    const m = Math.min(SLIDE_MS, half);
    const k = width / 1080;
    const u = m > 0 ? Math.min(1, Math.max(0, ms / m)) : 1;
    state.dy = Math.round(SLIDE_PX * k) * (1 - u);
    state.opacity = fad(Math.min(SLIDE_MS, half), Math.min(SLIDE_OUT_MS, half));
  } else if (ov.animation === "fade") {
    const f = Math.min(FADE_MS, half);
    state.opacity = fad(f, f);
  } else if (ov.animation === "pop") {
    const p = Math.min(POP_MS, half);
    state.opacity = fad(p, p);
    const u = p > 0 ? Math.min(1, Math.max(0, ms / p)) : 1;
    state.scale = 0.7 + 0.3 * u;
  } else if (ov.animation === "typewriter") {
    const reveal = Math.min(Math.max(TYPEWRITER_MIN_MS, TYPEWRITER_CHAR_MS * nVisible), TYPEWRITER_MAX_MS, Math.round(durMs * 0.6));
    let count = 0;
    for (let idx = 0; idx < nVisible; idx++) {
      const t0 = Math.round((reveal * idx) / Math.max(1, nVisible));
      if (ms >= t0 + 1) count++;
      else break;
    }
    state.visibleChars = count;
  }
  return state;
}
