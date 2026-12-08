import { describe, expect, it } from "vitest";

import { DEFAULT_SUBTITLE_STYLE } from "@/lib/api/constants";
import type { FontInfo, SubtitleStyle, SubtitleTrack } from "@/lib/api/types";
import {
  activeCue,
  activeWordIndex,
  cueRenderWords,
  displayText,
  fontFaceCss,
  hexToRgba,
  libassEmScale,
  resolveFontFace,
  subtitleCss,
  subtitleFontFamilies,
  subtitleMetrics,
} from "@/lib/subtitle-render";

const FILES = [
  "Anton-Regular.ttf",
  "BebasNeue-Regular.ttf",
  "Inter-Bold.ttf",
  "Inter-Medium.ttf",
  "Inter-SemiBold.ttf",
  "Inter[opsz,wght].ttf",
  "Montserrat-Bold.ttf",
  "Montserrat-ExtraBold.ttf",
  "Montserrat-Regular.ttf",
  "Montserrat[wght].ttf",
  "Poppins-Bold.ttf",
  "Poppins-ExtraBold.ttf",
];
const WEIGHTS: Record<string, string> = { Regular: "400", Medium: "500", SemiBold: "600", Bold: "700", ExtraBold: "800" };

/** Same parsing as backend `parse_font_filename`. */
const FONTS: FontInfo[] = FILES.map((file) => {
  const stem = file.replace(/\.ttf$/, "");
  const variable = stem.includes("[");
  const [raw, variant = ""] = stem.replace(/\[.*\]$/, "").split("-");
  return {
    family: raw.replace(/(?<=[a-z])(?=[A-Z])/g, " "),
    file,
    url: `/api/media/fonts/${file}`,
    weight: variable ? "100 900" : (WEIGHTS[variant] ?? "400"),
    style: "normal",
  };
});

// Presets copied from backend/app/services/subtitles.py
const BOLD_POP: SubtitleStyle = DEFAULT_SUBTITLE_STYLE;
const BOXED: SubtitleStyle = {
  ...DEFAULT_SUBTITLE_STYLE,
  preset: "boxed",
  font_weight: 700,
  font_size: 60,
  uppercase: false,
  outline_width: 0,
  shadow_depth: 0,
  box_color: "#111113",
  box_opacity: 0.75,
  position_y: 0.72,
  max_words_per_cue: 5,
  max_chars_per_line: 26,
};
const MINIMAL: SubtitleStyle = {
  ...DEFAULT_SUBTITLE_STYLE,
  preset: "minimal",
  font_family: "Inter",
  font_weight: 500,
  font_size: 48,
  uppercase: false,
  highlight_mode: "none",
  outline_width: 2,
  shadow_depth: 0,
  position_y: 0.8,
  max_words_per_cue: 7,
  max_chars_per_line: 34,
};

const TRACK: SubtitleTrack = {
  language: "en",
  translated_from: null,
  edited: false,
  cues: [
    {
      id: 1,
      start: 0,
      end: 1.2,
      text: "hello there world",
      words: [
        { start: 0, end: 0.4, text: "hello" },
        { start: 0.5, end: 0.8, text: "there" },
        { start: 0.9, end: 1.1, text: "world" },
      ],
    },
    { id: 2, start: 1.3, end: 2, text: "a much longer cue that wraps over lines", words: [] },
  ],
};

describe("subtitle metrics match backend to_ass", () => {
  // [style, outW, outH, ASS font size, \pos y] computed with backend subtitles.to_ass for TRACK
  const cases: Array<[string, SubtitleStyle, number, number, number, number]> = [
    ["bold_pop", BOLD_POP, 1080, 1920, 72, 1344],
    ["bold_pop", BOLD_POP, 720, 1280, 48, 896],
    ["bold_pop", BOLD_POP, 1080, 1080, 72, 718],
    ["boxed", BOXED, 1080, 1920, 60, 1357],
    ["boxed", BOXED, 720, 1280, 40, 905],
    ["boxed", BOXED, 1080, 1080, 60, 727],
    ["minimal", MINIMAL, 1080, 1920, 48, 1380],
    ["minimal", MINIMAL, 720, 1280, 32, 920],
    ["minimal", MINIMAL, 1080, 1080, 48, 750],
  ];
  it.each(cases)("%s at %ix%i", (_name, style, w, h, size, posY) => {
    const m = subtitleMetrics(style, TRACK, w, h, w, h);
    expect(m.assSize).toBe(size);
    expect(m.centerY).toBe(posY);
    expect(m.marginX).toBe(Math.round(w * 0.08));
  });

  it("scales to the preview frame", () => {
    const full = subtitleMetrics(BOLD_POP, TRACK, 1080, 1920, 1080, 1920);
    const small = subtitleMetrics(BOLD_POP, TRACK, 1080, 1920, 270, 480);
    expect(small.fontSize).toBeCloseTo(full.fontSize / 4, 9);
    expect(small.centerY).toBeCloseTo(1344 / 4, 9);
    expect(small.outline).toBeCloseTo(6 / 4, 9);
    // libass em size of Montserrat: 72 · 1000 / (1109 + 453)
    expect(full.fontSize).toBeCloseTo((72 * 1000) / 1562, 9);
    expect(full.lineHeight).toBe(72);
  });

  it("drops outline/shadow in box mode and adds the box", () => {
    const m = subtitleMetrics(BOXED, TRACK, 1080, 1920, 1080, 1920);
    expect(m.shadow).toBe(0);
    expect(m.boxPad).toBeCloseTo(10.8, 9);
    const css = subtitleCss(BOXED, m);
    expect(css.text.backgroundColor).toBe("rgba(17, 17, 19, 0.75)");
    expect(css.text.WebkitTextStroke).toBeUndefined();
    const pop = subtitleCss(BOLD_POP, subtitleMetrics(BOLD_POP, TRACK, 1080, 1920, 1080, 1920));
    expect(pop.text.WebkitTextStroke).toBe("12px #000000");
    expect(pop.text.paintOrder).toBe("stroke fill");
    expect(pop.activeWord.color).toBe("#FACC15");
  });
});

describe("fonts", () => {
  it("resolves the nearest static weight like resolve_ass_font", () => {
    expect(resolveFontFace("Montserrat", 800, FONTS)).toEqual({ family: "Montserrat", weight: 800, file: "Montserrat-ExtraBold.ttf" });
    expect(resolveFontFace("Inter", 650, FONTS).file).toBe("Inter-Bold.ttf"); // tie 600/700 → heavier
    expect(resolveFontFace("Poppins", 750, FONTS).weight).toBe(800);
    expect(resolveFontFace("Bebas Neue", 700, FONTS).file).toBe("BebasNeue-Regular.ttf");
    expect(resolveFontFace("Unknown", 700, FONTS)).toEqual({ family: "Unknown", weight: 700, file: null });
  });

  it("only declares static files", () => {
    const css = fontFaceCss(FONTS, (p) => `http://x${p}`);
    expect(css).not.toContain("[opsz");
    expect(css).toContain('font-family:"ClipStudio Montserrat";src:url("http://x/api/media/fonts/Montserrat-ExtraBold.ttf") format("truetype");font-weight:800');
    expect(subtitleFontFamilies(FONTS)).toEqual(["Anton", "Bebas Neue", "Inter", "Montserrat", "Poppins"]);
  });

  it("has libass em scales for the bundled families", () => {
    expect(libassEmScale("Bebas Neue")).toBeCloseTo(1000 / 1300, 9);
    expect(libassEmScale("inter")).toBeCloseTo(2048 / 2478, 9);
  });
});

describe("cues and words", () => {
  it("finds the active cue", () => {
    expect(activeCue(TRACK, 0)?.id).toBe(1);
    expect(activeCue(TRACK, 1.2)).toBeNull();
    expect(activeCue(TRACK, 1.5)?.id).toBe(2);
    expect(activeCue(null, 1)).toBeNull();
  });

  it("tiles word highlights like the ASS events", () => {
    const cue = TRACK.cues[0];
    expect(activeWordIndex(cue, 0)).toBe(0);
    expect(activeWordIndex(cue, 0.45)).toBe(0); // gap keeps the previous word
    expect(activeWordIndex(cue, 0.5)).toBe(1);
    expect(activeWordIndex(cue, 1.15)).toBe(2);
    expect(activeWordIndex(TRACK.cues[1], 1.5)).toBe(-1);
  });

  it("renders words uppercased and escaped", () => {
    expect(cueRenderWords(TRACK.cues[0], BOLD_POP, 0.6)).toEqual([
      { text: "HELLO", active: false },
      { text: "THERE", active: true },
      { text: "WORLD", active: false },
    ]);
    expect(cueRenderWords(TRACK.cues[0], MINIMAL, 0.6)).toEqual([{ text: "hello there world", active: false }]);
    expect(displayText("a {b} \\c", false)).toBe("a (b) /c");
    expect(hexToRgba("#8B5CF6", 0.5)).toBe("rgba(139, 92, 246, 0.5)");
  });
});
