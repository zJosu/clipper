import { describe, expect, it } from "vitest";

import {
  formatBytes,
  formatDuration,
  formatPercent,
  formatTimestamp,
  parseTimestamp,
  relativeTime,
  scoreColor,
} from "@/lib/format";

describe("formatTimestamp", () => {
  it("formats mm:ss.s under an hour", () => {
    expect(formatTimestamp(0)).toBe("00:00.0");
    expect(formatTimestamp(201.45)).toBe("03:21.4");
    expect(formatTimestamp(59.99)).toBe("00:59.9");
    expect(formatTimestamp(1.3)).toBe("00:01.3");
  });
  it("supports precision options", () => {
    expect(formatTimestamp(201.456, { decimals: 0 })).toBe("03:21");
    expect(formatTimestamp(201.456, { decimals: 2 })).toBe("03:21.45");
  });
  it("formats h:mm:ss above an hour", () => {
    expect(formatTimestamp(3801.7)).toBe("1:03:21");
    expect(formatTimestamp(3801.7, { forceDecimals: true })).toBe("1:03:21.7");
  });
  it("handles invalid and negative input", () => {
    expect(formatTimestamp(null)).toBe("00:00.0");
    expect(formatTimestamp(Number.NaN, { decimals: 0 })).toBe("00:00");
    expect(formatTimestamp(-5.5)).toBe("-00:05.5");
  });
});

describe("parseTimestamp", () => {
  it("parses the formats produced by formatTimestamp", () => {
    expect(parseTimestamp("03:21.4")).toBeCloseTo(201.4);
    expect(parseTimestamp("1:03:21")).toBe(3801);
    expect(parseTimestamp("95.5")).toBe(95.5);
  });
  it("rejects invalid input", () => {
    expect(parseTimestamp("")).toBeNull();
    expect(parseTimestamp("1:75")).toBeNull();
    expect(parseTimestamp("a:10")).toBeNull();
    expect(parseTimestamp("1:2:3:4")).toBeNull();
  });
});

describe("formatDuration", () => {
  it("formats human durations", () => {
    expect(formatDuration(4.5)).toBe("4.5s");
    expect(formatDuration(42)).toBe("42s");
    expect(formatDuration(185)).toBe("3m 05s");
    expect(formatDuration(3720)).toBe("1h 02m");
    expect(formatDuration(null)).toBe("—");
  });
});

describe("formatBytes", () => {
  it("uses binary units", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1.4 * 1024 ** 2)).toBe("1.4 MB");
    expect(formatBytes(12 * 1024 ** 3)).toBe("12 GB");
    expect(formatBytes(undefined)).toBe("—");
  });
});

describe("relativeTime", () => {
  const now = new Date("2026-12-06T12:00:00Z").getTime();
  it("formats past and future offsets", () => {
    expect(relativeTime(new Date(now - 10_000), now)).toBe("just now");
    expect(relativeTime(new Date(now - 5 * 60_000), now)).toBe("5 min ago");
    expect(relativeTime(new Date(now - 3 * 3600_000), now)).toBe("3 h ago");
    expect(relativeTime(new Date(now - 26 * 3600_000), now)).toBe("yesterday");
    expect(relativeTime(new Date(now - 4 * 86_400_000), now)).toBe("4 days ago");
    expect(relativeTime(new Date(now + 5 * 60_000), now)).toBe("in 5 min");
  });
  it("falls back to dates for older values and handles invalid input", () => {
    expect(relativeTime("2026-03-03T12:00:00Z", now)).toBe("Mar 3");
    expect(relativeTime("2024-03-03T12:00:00Z", now)).toBe("Mar 3, 2024");
    expect(relativeTime("not a date", now)).toBe("—");
  });
});

describe("scoreColor / formatPercent", () => {
  it("maps scores to tiers", () => {
    expect(scoreColor(92).tier).toBe("excellent");
    expect(scoreColor(65).tier).toBe("good");
    expect(scoreColor(40).tier).toBe("fair");
    expect(scoreColor(12).tier).toBe("low");
    expect(scoreColor(null).tier).toBe("low");
  });
  it("formats fractions", () => {
    expect(formatPercent(0.423)).toBe("42%");
    expect(formatPercent(1.5)).toBe("100%");
  });
});
