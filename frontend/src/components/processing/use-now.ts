"use client";

import { useSyncExternalStore } from "react";

/** Shared 1 s clock so every elapsed-time display ticks together without per-component intervals. */
const listeners = new Set<() => void>();
let now = 0;
let timer: ReturnType<typeof setInterval> | undefined;

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  if (timer === undefined) {
    now = Date.now();
    timer = setInterval(() => {
      now = Date.now();
      for (const l of listeners) l();
    }, 1000);
  }
  return () => {
    listeners.delete(cb);
    if (listeners.size === 0 && timer !== undefined) {
      clearInterval(timer);
      timer = undefined;
    }
  };
}

function noopSubscribe(): () => void {
  return () => {};
}

function getSnapshot(): number {
  if (now === 0) now = Date.now();
  return now;
}

function getServerSnapshot(): number {
  return 0;
}

/**
 * Current time in ms, re-rendering every second while `live` is true. When not live, returns the
 * last known time (no re-renders). Returns 0 during server rendering.
 */
export function useNow(live = true): number {
  return useSyncExternalStore(live ? subscribe : noopSubscribe, getSnapshot, getServerSnapshot);
}

/** Seconds between two ISO timestamps (or until `nowMs` when `end` is missing). Null if not started. */
export function elapsedSeconds(start: string | null, end: string | null, nowMs: number): number | null {
  if (!start) return null;
  const s = Date.parse(start);
  if (!Number.isFinite(s)) return null;
  const e = end ? Date.parse(end) : nowMs;
  if (!Number.isFinite(e) || e === 0) return null;
  return Math.max(0, (e - s) / 1000);
}

/** "0:42", "12:05", "1:02:09" */
export function formatElapsed(seconds: number | null): string {
  if (seconds === null) return "";
  const t = Math.floor(seconds);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}
