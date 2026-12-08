/** URL helpers for the new-project form (pure, unit-tested). */

/** Normalize user input into an http(s) URL, or null when it isn't one. */
export function normalizeSourceUrl(raw: string): string | null {
  let s = raw.trim();
  if (!s) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) {
    if (/^(www\.|m\.)?(youtube\.com|youtu\.be)\//i.test(s) || /^[\w-]+(\.[\w-]+)+\//.test(s)) s = `https://${s}`;
    else return null;
  }
  try {
    const u = new URL(s);
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    if (!u.hostname.includes(".") && u.hostname !== "localhost") return null;
    return u.toString();
  } catch {
    return null;
  }
}

export function looksLikeUrl(text: string): boolean {
  return /^(https?:\/\/|www\.|youtu\.be\/|youtube\.com\/|m\.youtube\.com\/)/i.test(text.trim());
}
