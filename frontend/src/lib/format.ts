/** Display formatting helpers (pure, locale-stable for hydration safety where possible). */

function finite(n: number | null | undefined): n is number {
  return typeof n === "number" && Number.isFinite(n);
}

/**
 * Human duration: "42s", "3m 05s", "1h 02m". Sub-10 s values keep one decimal ("4.5s").
 * Returns "—" for null/invalid input.
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (!finite(seconds) || seconds < 0) return "—";
  if (seconds < 10) {
    const v = Math.round(seconds * 10) / 10;
    return `${Number.isInteger(v) ? v.toFixed(0) : v.toFixed(1)}s`;
  }
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

export interface TimestampOptions {
  /** fractional digits for seconds (default 1; ignored when the value is ≥ 1 h unless `forceDecimals`) */
  decimals?: 0 | 1 | 2 | 3;
  /** keep decimals even for ≥ 1 h values */
  forceDecimals?: boolean;
}

/**
 * Timeline timestamp: "03:21.4" (mm:ss.s) under an hour, "1:03:21" (h:mm:ss) above.
 * Values are floored (not rounded) at the requested precision so a playhead never shows a
 * time it has not reached yet.
 */
export function formatTimestamp(seconds: number | null | undefined, opts: TimestampOptions = {}): string {
  const decimalsOpt = opts.decimals ?? 1;
  if (!finite(seconds)) return decimalsOpt > 0 ? `00:00.${"0".repeat(decimalsOpt)}` : "00:00";
  const negative = seconds < 0;
  const abs = Math.abs(seconds);
  const hours = Math.floor(abs / 3600);
  const decimals = hours > 0 && !opts.forceDecimals ? 0 : decimalsOpt;
  const factor = 10 ** decimals;
  // floor with a small epsilon to avoid 1.2999999 → 1.2
  const scaled = Math.floor(abs * factor + 1e-6);
  const wholeSeconds = Math.floor(scaled / factor);
  const frac = scaled % factor;
  const h = Math.floor(wholeSeconds / 3600);
  const m = Math.floor((wholeSeconds % 3600) / 60);
  const s = wholeSeconds % 60;
  const fracStr = decimals > 0 ? `.${String(frac).padStart(decimals, "0")}` : "";
  const body =
    h > 0
      ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}${fracStr}`
      : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}${fracStr}`;
  return negative ? `-${body}` : body;
}

/** Parse "1:02:03.5", "02:03.5", "123.5" into seconds. Returns null when invalid. */
export function parseTimestamp(input: string): number | null {
  const text = input.trim();
  if (!text) return null;
  const parts = text.split(":");
  if (parts.length > 3) return null;
  let total = 0;
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    const isLast = i === parts.length - 1;
    if (!(isLast ? /^\d+(\.\d+)?$/ : /^\d+$/).test(part)) return null;
    const value = Number(part);
    if (i > 0 && value >= 60) return null;
    total = total * 60 + value;
  }
  return total;
}

const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** "0 B", "512 B", "1.4 MB", "12 GB" (base 1024, 1 decimal under 10). */
export function formatBytes(bytes: number | null | undefined): string {
  if (!finite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < BYTE_UNITS.length - 1) {
    value /= 1024;
    unit++;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value).toString()} ${BYTE_UNITS[unit]}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;

/**
 * Relative time: "just now", "5 min ago", "3 h ago", "yesterday", "4 days ago", "Mar 3", "Mar 3, 2024".
 * Future dates: "in 5 min". Accepts ISO strings, Date or epoch ms.
 */
export function relativeTime(value: string | number | Date | null | undefined, now: number = Date.now()): string {
  if (value === null || value === undefined || value === "") return "—";
  const date = value instanceof Date ? value : new Date(value);
  const t = date.getTime();
  if (!Number.isFinite(t)) return "—";
  const diffS = Math.round((now - t) / 1000);
  const abs = Math.abs(diffS);
  const future = diffS < 0;
  const fmt = (n: number, unit: string) => (future ? `in ${n} ${unit}` : `${n} ${unit} ago`);
  if (abs < 45) return future ? "in a few seconds" : "just now";
  if (abs < 3600) return fmt(Math.max(1, Math.round(abs / 60)), "min");
  if (abs < 86_400) return fmt(Math.round(abs / 3600), "h");
  const days = Math.round(abs / 86_400);
  if (days === 1) return future ? "tomorrow" : "yesterday";
  if (days < 7) return fmt(days, "days");
  const sameYear = date.getFullYear() === new Date(now).getFullYear();
  const base = `${MONTHS[date.getMonth()]} ${date.getDate()}`;
  return sameYear ? base : `${base}, ${date.getFullYear()}`;
}

/** Absolute date-time for tooltips: "Dec 6, 2026, 14:05". */
export function formatDateTime(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const date = value instanceof Date ? value : new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  return `${MONTHS[date.getMonth()]} ${date.getDate()}, ${date.getFullYear()}, ${hh}:${mm}`;
}

/** 0-1 → "42%". */
export function formatPercent(fraction: number | null | undefined, decimals = 0): string {
  if (!finite(fraction)) return "—";
  return `${(Math.min(1, Math.max(0, fraction)) * 100).toFixed(decimals)}%`;
}

export type ScoreTier = "excellent" | "good" | "fair" | "low";

export interface ScoreColor {
  tier: ScoreTier;
  label: string;
  /** text color utility */
  text: string;
  /** subtle background utility */
  bg: string;
  /** border / ring utility */
  border: string;
  /** solid fill utility (bars, dots) */
  fill: string;
}

/**
 * Color scale for heuristic 0-100 scores (theme tokens, readable in dark and light):
 * ≥ 80 excellent (violet) · ≥ 60 good (foreground) · ≥ 40 fair (warning) · else low (muted).
 */
export function scoreColor(score: number | null | undefined): ScoreColor {
  const s = finite(score) ? score : 0;
  if (s >= 80)
    return { tier: "excellent", label: "Excellent", text: "text-primary", bg: "bg-primary/12", border: "border-primary/30", fill: "bg-primary" };
  if (s >= 60)
    return { tier: "good", label: "Good", text: "text-foreground", bg: "bg-secondary", border: "border-border", fill: "bg-foreground" };
  if (s >= 40)
    return { tier: "fair", label: "Fair", text: "text-warning", bg: "bg-warning/12", border: "border-warning/30", fill: "bg-warning" };
  return { tier: "low", label: "Low", text: "text-muted-foreground", bg: "bg-muted", border: "border-border", fill: "bg-muted-foreground" };
}
