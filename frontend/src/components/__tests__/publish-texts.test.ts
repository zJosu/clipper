import { describe, expect, it } from "vitest";

import {
  allWithinLimits,
  captionWithHashtags,
  checkLimits,
  emptyPublishTexts,
  formatHashtags,
  hasPublishTexts,
  parseHashtags,
} from "@/components/results/publish-texts";
import { templateFeatures, newTemplate, watermarkRect, validateTemplate } from "@/components/templates/template-model";

describe("hashtags", () => {
  it("parses free text into clean unique tags", () => {
    expect(parseHashtags("#shorts #Cine, sci-fi  #shorts ##blender")).toEqual(["shorts", "Cine", "scifi", "blender"]);
    expect(parseHashtags("  ")).toEqual([]);
    expect(parseHashtags("#café #niño")).toEqual(["café", "niño"]);
  });

  it("formats tags with #", () => {
    expect(formatHashtags(["a", "#b"])).toBe("#a #b");
  });
});

describe("captions and limits", () => {
  it("joins caption and hashtags", () => {
    expect(captionWithHashtags({ title: "", caption: " Hello ", hashtags: ["x", "y"] })).toBe("Hello\n\n#x #y");
    expect(captionWithHashtags({ title: "", caption: "", hashtags: ["x"] })).toBe("#x");
    expect(captionWithHashtags({ title: "", caption: "Body", hashtags: [] })).toBe("Body");
  });

  it("checks platform limits", () => {
    const longTitle = "x".repeat(101);
    const yt = checkLimits("youtube", { title: longTitle, caption: "ok", hashtags: [] });
    expect(yt.titleOver).toBe(true);
    expect(yt.titleLength).toBe(101);
    const ig = checkLimits("instagram", { title: "", caption: "", hashtags: Array.from({ length: 31 }, (_, i) => `t${i}`) });
    expect(ig.hashtagsOver).toBe(true);
    const tt = checkLimits("tiktok", { title: "", caption: "y".repeat(2195), hashtags: ["abc"] });
    // 2195 + "\n\n" + "#abc" = 2201
    expect(tt.captionLength).toBe(2201);
    expect(tt.captionOver).toBe(true);
  });

  it("counts emoji as one character", () => {
    expect(checkLimits("youtube", { title: "🔥🔥", caption: "", hashtags: [] }).titleLength).toBe(2);
  });

  it("detects empty texts", () => {
    const p = emptyPublishTexts();
    expect(hasPublishTexts(p)).toBe(false);
    expect(hasPublishTexts(null)).toBe(false);
    expect(allWithinLimits(p)).toBe(true);
    p.tiktok.caption = "hi";
    expect(hasPublishTexts(p)).toBe(true);
  });
});

describe("template model", () => {
  it("places the watermark like the renderer", () => {
    const wm = { position: "top_right" as const, scale: 0.2, margin: 0.05 };
    expect(watermarkRect(wm, 2, 1000, 2000)).toEqual({ left: 750, top: 50, width: 200, height: 100 });
    expect(watermarkRect({ ...wm, position: "bottom_left" }, 1, 1000, 2000)).toEqual({ left: 50, top: 1750, width: 200, height: 200 });
    expect(watermarkRect({ ...wm, position: "center" }, 1, 1000, 2000)).toEqual({ left: 400, top: 900, width: 200, height: 200 });
  });

  it("summarizes and validates", () => {
    const t = newTemplate("Brand");
    expect(templateFeatures(t)).toEqual(["Hook 3s", "Auto zoom"]);
    expect(validateTemplate(t)).toBeNull();
    expect(validateTemplate({ ...t, name: "  " })).not.toBeNull();
    expect(
      templateFeatures({ ...t, auto_zoom: false, default_transition: { type: "fade_black", duration: 0.3 }, watermark: { asset_id: "a", position: "center", scale: 0.2, opacity: 1, margin: 0 } }),
    ).toEqual(["Hook 3s", "Fade to black", "Watermark"]);
  });
});
