/** Publish texts helpers (pure, unit-tested): platform limits, hashtag parsing, copy text. */
import type { PlatformText, PublishTexts } from "@/lib/api/types";

export type Platform = "youtube" | "tiktok" | "instagram";

export const PLATFORMS: { id: Platform; label: string }[] = [
  { id: "youtube", label: "YouTube Shorts" },
  { id: "tiktok", label: "TikTok" },
  { id: "instagram", label: "Instagram Reels" },
];

export interface PlatformLimits {
  /** max title length; null → the platform has no title field */
  title: number | null;
  /** max length of the caption/description INCLUDING the hashtags line */
  caption: number;
  /** max number of hashtags; null → no specific limit */
  hashtags: number | null;
}

/** Published platform limits (characters). */
export const PLATFORM_LIMITS: Record<Platform, PlatformLimits> = {
  youtube: { title: 100, caption: 5000, hashtags: 15 },
  tiktok: { title: null, caption: 2200, hashtags: null },
  instagram: { title: null, caption: 2200, hashtags: 30 },
};

export function emptyPublishTexts(language: string | null = null): PublishTexts {
  const empty = (): PlatformText => ({ title: "", caption: "", hashtags: [] });
  return { language, youtube: empty(), tiktok: empty(), instagram: empty(), generated: false, edited: false };
}

/** "#a #b, c" → ["a", "b", "c"] (no "#", no spaces, deduplicated case-insensitively, order kept). */
export function parseHashtags(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of text.split(/[\s,]+/)) {
    const tag = raw.replace(/^#+/, "").replace(/[^\p{L}\p{N}_]/gu, "");
    if (!tag) continue;
    const key = tag.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(tag);
  }
  return out;
}

export function formatHashtags(tags: readonly string[]): string {
  return tags.map((t) => `#${t.replace(/^#+/, "")}`).join(" ");
}

/** Text that is pasted as the caption/description: body + blank line + hashtags. */
export function captionWithHashtags(t: PlatformText): string {
  const tags = formatHashtags(t.hashtags);
  const body = t.caption.trim();
  if (!tags) return body;
  return body ? `${body}\n\n${tags}` : tags;
}

export interface LimitCheck {
  titleLength: number;
  captionLength: number;
  hashtagCount: number;
  titleOver: boolean;
  captionOver: boolean;
  hashtagsOver: boolean;
}

/** Character counts (code points, as the platforms count them) and whether each limit is exceeded. */
export function checkLimits(platform: Platform, t: PlatformText): LimitCheck {
  const lim = PLATFORM_LIMITS[platform];
  const titleLength = [...t.title].length;
  const captionLength = [...captionWithHashtags(t)].length;
  return {
    titleLength,
    captionLength,
    hashtagCount: t.hashtags.length,
    titleOver: lim.title !== null && titleLength > lim.title,
    captionOver: captionLength > lim.caption,
    hashtagsOver: lim.hashtags !== null && t.hashtags.length > lim.hashtags,
  };
}

/** True when every platform is within its limits. */
export function allWithinLimits(p: PublishTexts): boolean {
  return PLATFORMS.every(({ id }) => {
    const c = checkLimits(id, p[id]);
    return !c.titleOver && !c.captionOver && !c.hashtagsOver;
  });
}

/** True when the texts have any content. */
export function hasPublishTexts(p: PublishTexts | null | undefined): boolean {
  if (!p) return false;
  return PLATFORMS.some(({ id }) => !!(p[id].title || p[id].caption || p[id].hashtags.length));
}
