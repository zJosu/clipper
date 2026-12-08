import { describe, expect, it } from "vitest";

import { nextFreeRange } from "@/lib/source-ranges";
import { nextToProbe, parseUrlList } from "@/components/dashboard/url-list";

describe("parseUrlList", () => {
  it("splits lines, normalizes and dedupes", () => {
    const r = parseUrlList(
      [
        "https://www.youtube.com/watch?v=R6MlUcmOul8",
        "",
        "  youtu.be/abc123  ",
        "# a comment",
        "https://www.youtube.com/watch?v=R6MlUcmOul8",
        "not a url",
        "https://a.example.com/v.mp4, https://b.example.com/v.mp4",
      ].join("\n"),
    );
    expect(r.urls).toEqual([
      "https://www.youtube.com/watch?v=R6MlUcmOul8",
      "https://youtu.be/abc123",
      "https://a.example.com/v.mp4",
      "https://b.example.com/v.mp4",
    ]);
    expect(r.invalid).toEqual(["not a url"]);
    expect(r.duplicates).toBe(1);
  });

  it("dedupes against already listed URLs", () => {
    const r = parseUrlList("https://x.example.com/a\nhttps://x.example.com/b", ["https://x.example.com/a"]);
    expect(r.urls).toEqual(["https://x.example.com/b"]);
    expect(r.duplicates).toBe(1);
  });

  it("reports invalid tokens mixed with URLs", () => {
    const r = parseUrlList("https://x.example.com/a foo");
    expect(r.urls).toEqual(["https://x.example.com/a"]);
    expect(r.invalid).toEqual(["foo"]);
  });
});

describe("nextToProbe", () => {
  it("respects the concurrency limit", () => {
    expect(nextToProbe(["pending", "pending", "pending", "pending"])).toEqual([0, 1, 2]);
    expect(nextToProbe(["probing", "ok", "pending", "pending", "probing"])).toEqual([2]);
    expect(nextToProbe(["probing", "probing", "probing", "pending"])).toEqual([]);
    expect(nextToProbe(["ok", "error"])).toEqual([]);
  });
});

describe("nextFreeRange", () => {
  it("starts at 0 on an empty selection", () => {
    expect(nextFreeRange([], 600)).toEqual({ start: 0, end: 100 });
  });

  it("uses the largest gap, centred and apart from neighbours", () => {
    const r = nextFreeRange([{ start: 0, end: 100 }], 600);
    expect(r).toEqual({ start: 302.5, end: 402.5 });
    // never touches the existing range (would merge)
    expect(nextFreeRange([{ start: 0, end: 590 }], 600)!.start).toBeGreaterThan(590);
  });

  it("returns null when no gap is long enough", () => {
    expect(nextFreeRange([{ start: 0, end: 600 }], 600)).toBeNull();
    expect(nextFreeRange([{ start: 0, end: 599.5 }], 600)).toBeNull();
  });
});
