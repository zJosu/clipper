"use client";

import { useEffect, useRef, type CSSProperties } from "react";

import type { Rect } from "@/lib/geometry";

type FrameCallbackVideo = HTMLVideoElement & {
  requestVideoFrameCallback?: (cb: () => void) => number;
  cancelVideoFrameCallback?: (handle: number) => void;
};

/**
 * Canvas that mirrors a region of a playing <video> (no second decoder): used for the blurred FIT background and
 * the bottom SPLIT panel. Redraws on every presented video frame (requestVideoFrameCallback) and after seeks.
 */
export function VideoMirror({
  video,
  crop,
  width,
  height,
  resolution = 1,
  className,
  style,
}: {
  video: HTMLVideoElement | null;
  /** source region (video pixels) */
  crop: Rect;
  /** CSS size */
  width: number;
  height: number;
  /** backing store scale relative to CSS px × devicePixelRatio (lower for blurred backgrounds) */
  resolution?: number;
  className?: string;
  style?: CSSProperties;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const cropRef = useRef(crop);

  useEffect(() => {
    cropRef.current = crop;
  });

  useEffect(() => {
    const canvas = canvasRef.current;
    const v = video as FrameCallbackVideo | null;
    if (!canvas || !v) return;
    const dpr = typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1;
    canvas.width = Math.max(2, Math.round(width * dpr * resolution));
    canvas.height = Math.max(2, Math.round(height * dpr * resolution));
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.imageSmoothingQuality = "high";
    let disposed = false;
    let handle = 0;
    let raf = 0;
    const draw = () => {
      if (v.readyState < 2) return;
      const c = cropRef.current;
      try {
        ctx.drawImage(v, c.x, c.y, c.w, c.h, 0, 0, canvas.width, canvas.height);
      } catch {
        /* frame not decodable yet */
      }
    };
    const onFrame = () => {
      if (disposed) return;
      draw();
      handle = v.requestVideoFrameCallback ? v.requestVideoFrameCallback(onFrame) : 0;
    };
    const loop = () => {
      if (disposed) return;
      draw();
      raf = requestAnimationFrame(loop);
    };
    if (v.requestVideoFrameCallback) handle = v.requestVideoFrameCallback(onFrame);
    else raf = requestAnimationFrame(loop);
    const events = ["loadeddata", "seeked", "pause"] as const;
    for (const ev of events) v.addEventListener(ev, draw);
    draw();
    return () => {
      disposed = true;
      if (handle && v.cancelVideoFrameCallback) v.cancelVideoFrameCallback(handle);
      if (raf) cancelAnimationFrame(raf);
      for (const ev of events) v.removeEventListener(ev, draw);
    };
  }, [video, width, height, resolution, crop.x, crop.y, crop.w, crop.h]);

  return <canvas ref={canvasRef} className={className} style={{ width, height, ...style }} aria-hidden />;
}
