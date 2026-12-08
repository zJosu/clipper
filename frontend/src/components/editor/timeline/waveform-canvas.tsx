"use client";

import { useEffect, useRef } from "react";

import type { Waveform } from "@/lib/api/types";

/**
 * Canvas waveform of the visible time range (peaks from GET /api/projects/{id}/waveform, 0–1 per bucket).
 * Inside the clip range bars are violet, outside neutral. Redrawn only when the view / range changes.
 */
export function WaveformCanvas({
  waveform,
  viewStart,
  pps,
  width,
  height,
  clipStart,
  clipEnd,
}: {
  waveform: Waveform;
  viewStart: number;
  pps: number;
  width: number;
  height: number;
  clipStart: number;
  clipEnd: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || width <= 0 || height <= 0) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const peaks = waveform.peaks;
    const rate = waveform.peaks_per_second;
    if (!peaks.length || rate <= 0) return;
    const mid = height / 2;
    const amp = mid - 3;
    const pxPerPeak = pps / rate;
    const inside = "rgba(167, 139, 250, 0.95)"; // violet-400
    const outside = "rgba(113, 113, 122, 0.75)"; // zinc-500
    // centre line
    ctx.fillStyle = "rgba(255,255,255,0.06)";
    ctx.fillRect(0, mid - 0.5, width, 1);

    const level = (v: number) => Math.pow(Math.min(1, Math.max(0, v)), 0.7);
    if (pxPerPeak >= 3) {
      // zoomed in: one bar per peak
      const first = Math.max(0, Math.floor(viewStart * rate));
      const last = Math.min(peaks.length - 1, Math.ceil((viewStart + width / pps) * rate));
      const barW = Math.max(1, pxPerPeak - 1);
      for (let i = first; i <= last; i++) {
        const t = i / rate;
        const x = (t - viewStart) * pps;
        const h = Math.max(1, level(peaks[i]) * amp);
        ctx.fillStyle = t >= clipStart && t < clipEnd ? inside : outside;
        ctx.fillRect(x, mid - h, barW, h * 2);
      }
      return;
    }
    // zoomed out: max of the peaks covered by each 2 px column
    const col = 2;
    for (let x = 0; x < width; x += col) {
      const t0 = viewStart + x / pps;
      const t1 = viewStart + (x + col) / pps;
      const i0 = Math.max(0, Math.floor(t0 * rate));
      const i1 = Math.min(peaks.length, Math.max(i0 + 1, Math.ceil(t1 * rate)));
      if (i0 >= peaks.length) break;
      let v = 0;
      for (let i = i0; i < i1; i++) if (peaks[i] > v) v = peaks[i];
      const h = Math.max(0.5, level(v) * amp);
      const tm = (t0 + t1) / 2;
      ctx.fillStyle = tm >= clipStart && tm < clipEnd ? inside : outside;
      ctx.fillRect(x, mid - h, col - 0.5, h * 2);
    }
  }, [waveform, viewStart, pps, width, height, clipStart, clipEnd]);

  return <canvas ref={ref} className="pointer-events-none absolute inset-0" style={{ width, height }} aria-hidden />;
}
