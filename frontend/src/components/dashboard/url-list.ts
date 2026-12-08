/** Pure helpers for the "Multiple URLs" mode (unit-tested). */
import { normalizeSourceUrl } from "./source-url";

/** Max URLs per batch (BatchProjectCreate.urls max_length). */
export const MAX_BATCH_URLS = 50;
/** Probes running at the same time. */
export const PROBE_CONCURRENCY = 3;

export interface ParsedUrlList {
  /** normalized, deduplicated (also against `existing`), in input order */
  urls: string[];
  /** non-empty lines that are not URLs */
  invalid: string[];
  /** lines dropped because they were already listed */
  duplicates: number;
}

/**
 * Split pasted text into URLs: one per line, but also whitespace/comma separated tokens on a line.
 * Lines starting with "#" are comments.
 */
export function parseUrlList(text: string, existing: readonly string[] = []): ParsedUrlList {
  const seen = new Set(existing);
  const urls: string[] = [];
  const invalid: string[] = [];
  let duplicates = 0;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const tokens = line.split(/[\s,;]+/).filter(Boolean);
    const normalized = tokens.map((t) => normalizeSourceUrl(t));
    if (normalized.every((u) => u === null)) {
      invalid.push(line);
      continue;
    }
    normalized.forEach((u, i) => {
      if (u === null) {
        invalid.push(tokens[i]);
        return;
      }
      if (seen.has(u)) {
        duplicates++;
        return;
      }
      seen.add(u);
      urls.push(u);
    });
  }
  return { urls, invalid, duplicates };
}

/** Indices of items that may start probing now, given how many are already running. */
export function nextToProbe(
  statuses: readonly ("pending" | "probing" | "ok" | "error")[],
  concurrency = PROBE_CONCURRENCY,
): number[] {
  const running = statuses.filter((s) => s === "probing").length;
  const free = Math.max(0, concurrency - running);
  const out: number[] = [];
  for (let i = 0; i < statuses.length && out.length < free; i++) if (statuses[i] === "pending") out.push(i);
  return out;
}
