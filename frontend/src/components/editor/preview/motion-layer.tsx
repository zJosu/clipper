"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { mediaUrl } from "@/lib/api/client";
import { MOTION_READY_MESSAGE, motionPayload, motionVisible, type MotionMessage } from "@/lib/motion";
import { totalDuration } from "@/lib/timeline";

import { useDraft, useEditor } from "../editor-context";

/**
 * The motion graphics layer (keywords, progress bar, call to action) played live: the SAME HyperFrames template
 * the renderer uses, in editor mode (`/api/media/motion/index.html?editor=1`), in a transparent iframe at the
 * output size scaled to the frame. It is driven with postMessage: the spec on every change, the playhead on every
 * frame. Drawn over captions and texts and under the watermark, like FFmpeg composes it.
 */
export function MotionLayer({ frameW, outW, outH }: { frameW: number; outW: number; outH: number }) {
  const { controller } = useEditor();
  const draft = useDraft();
  const frameRef = useRef<HTMLIFrameElement>(null);
  // the page announces itself once its fonts are loaded; a new size loads a new page
  const [readySrc, setReadySrc] = useState<string | null>(null);
  const motion = draft.motion;
  const visible = motionVisible(motion);
  const duration = totalDuration(draft.segments);

  // the page is loaded once per output size (the spec and time are sent afterwards)
  const src = useMemo(() => mediaUrl(`/api/media/motion/index.html?editor=1&w=${outW}&h=${outH}`), [outW, outH]);
  const origin = useMemo(() => {
    try {
      return new URL(src, typeof window === "undefined" ? "http://localhost" : window.location.href).origin;
    } catch {
      return "*";
    }
  }, [src]);
  const ready = readySrc === src;

  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.source !== frameRef.current?.contentWindow || e.origin !== origin) return;
      if ((e.data as { type?: string } | null)?.type === MOTION_READY_MESSAGE) setReadySrc(src);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [origin, src]);

  const post = (msg: MotionMessage) => frameRef.current?.contentWindow?.postMessage(msg, origin);

  useEffect(() => {
    if (!ready) return;
    post({ type: "spec", spec: visible ? motionPayload(motion, duration) : null, width: outW, height: outH });
    post({ type: "seek", t: controller.time });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `post` only reads refs
  }, [ready, visible, motion, duration, outW, outH, controller]);

  useEffect(() => {
    if (!ready || !visible) return;
    return controller.onFrame((t) => post({ type: "seek", t }));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `post` only reads refs
  }, [ready, visible, controller]);

  if (!motion) return null;
  return (
    <iframe
      key={src}
      ref={frameRef}
      src={src}
      title="Motion graphics"
      aria-hidden
      tabIndex={-1}
      data-motion-layer=""
      className="pointer-events-none absolute top-0 left-0 z-10 origin-top-left border-0 bg-transparent"
      style={{
        width: outW,
        height: outH,
        transform: `scale(${frameW / outW})`,
        // same color scheme as the page inside, otherwise the browser paints an opaque backdrop
        colorScheme: "light",
        visibility: visible && ready ? "visible" : "hidden",
      }}
    />
  );
}
