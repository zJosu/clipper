import { afterEach, describe, expect, it, vi } from "vitest";

import {
  buildLogoTree,
  isLogoVariant,
  LOGO_VARIANTS,
  logoDataUrl,
  logoSvgMarkup,
  normalizeLogoVariant,
  serializeSvg,
} from "@/components/brand/logo-art";
import { API_BASE_URL } from "@/lib/api/client";
import { apiV2 } from "@/lib/api/client-v2";
import { queryKeys } from "@/lib/api/keys";

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubFetch(body: unknown, status = 200) {
  const calls: { url: string; init: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url, init });
      return new Response(status === 204 ? null : JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      });
    }),
  );
  return calls;
}

describe("apiV2 endpoints", () => {
  it("posts storyboard requests", async () => {
    const calls = stubFetch({ duration: 10, frames: [], chapters: [] });
    const res = await apiV2.sources.storyboard({ upload_id: "u1", count: 40 });
    expect(res.duration).toBe(10);
    expect(calls[0].url).toBe(`${API_BASE_URL}/api/sources/storyboard`);
    expect(calls[0].init.method).toBe("POST");
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ upload_id: "u1", count: 40 });
  });

  it("uses the documented paths and methods", async () => {
    const calls = stubFetch({});
    await apiV2.projects.batch({ urls: ["https://x.example.com/a"], rights_confirmation: { confirmed: true, basis: "own_content", note: "" } });
    await apiV2.projects.publishTexts("p 1");
    await apiV2.templates.list();
    await apiV2.templates.update("t1", {} as never);
    await apiV2.templates.apply({ template_id: "t1", clip_ids: ["c1"] });
    await apiV2.clips.publishTexts("c1", { language: "es" });
    await apiV2.clips.suggestHook("c1");
    await apiV2.clips.suggestZooms("c1");
    await apiV2.assets.list();
    expect(calls.map((c) => `${c.init.method} ${c.url.replace(API_BASE_URL, "")}`)).toEqual([
      "POST /api/projects/batch",
      "POST /api/projects/p%201/publish-texts",
      "GET /api/templates",
      "PUT /api/templates/t1",
      "POST /api/templates/apply",
      "POST /api/clips/c1/publish-texts",
      "POST /api/clips/c1/suggest-hook",
      "POST /api/clips/c1/suggest-zooms",
      "GET /api/assets",
    ]);
  });

  it("handles 204 deletes", async () => {
    const calls = stubFetch(null, 204);
    await expect(apiV2.templates.remove("t1")).resolves.toBeUndefined();
    await expect(apiV2.assets.remove("a1")).resolves.toBeUndefined();
    expect(calls.map((c) => c.init.method)).toEqual(["DELETE", "DELETE"]);
  });

  it("keys storyboards by source and count", () => {
    expect(queryKeys.storyboard({ url: "u" })).toEqual(["storyboard", "u", null, 60]);
    expect(queryKeys.storyboard({ upload_id: "x", count: 30 })).toEqual(["storyboard", null, "x", 30]);
  });
});

describe("logo artwork", () => {
  it("normalizes variants", () => {
    expect(LOGO_VARIANTS).toEqual(["a", "b", "c", "d"]);
    expect(isLogoVariant("c")).toBe(true);
    expect(isLogoVariant("z")).toBe(false);
    expect(normalizeLogoVariant("d")).toBe("d");
    expect(normalizeLogoVariant("legacy")).toBe("a");
    expect(normalizeLogoVariant(null)).toBe("a");
  });

  it("produces self-contained SVG markup for every variant and mode", () => {
    for (const v of LOGO_VARIANTS) {
      for (const mode of ["tile", "glyph", "mono"] as const) {
        const svg = logoSvgMarkup(v, mode);
        expect(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">')).toBe(true);
        expect(svg.endsWith("</svg>")).toBe(true);
        // every referenced id is defined
        for (const [, id] of svg.matchAll(/url\(#([^)]+)\)/g)) expect(svg).toContain(`id="${id}"`);
        if (mode === "tile") expect(svg).toContain("#191917");
        else expect(svg).toContain("currentColor");
      }
    }
  });

  it("uses unique ids per instance", () => {
    const a = serializeSvg(buildLogoTree("a", "tile", "one"));
    const b = serializeSvg(buildLogoTree("a", "tile", "two"));
    expect(a).toContain('id="one-m"');
    expect(b).toContain('id="two-m"');
  });

  it("encodes a favicon data URL", () => {
    const url = logoDataUrl("b");
    expect(url.startsWith("data:image/svg+xml,")).toBe(true);
    expect(decodeURIComponent(url.slice("data:image/svg+xml,".length))).toBe(logoSvgMarkup("b"));
  });
});
