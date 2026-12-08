"use client";

import { Fragment, useEffect, useMemo, useRef, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";

import type { FontInfo, TextOverlay } from "@/lib/api/types";
import {
  layoutOverlay,
  OVERLAY_BOX_PAD,
  OVERLAY_LINE_HEIGHT,
  overlayAnimState,
  visibleCharCount,
  type OverlayLayout,
} from "@/lib/overlay-layout";
import { cssFontStack, hexToRgba, libassEmScale, resolveFontFace, SHADOW_OPACITY } from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { usePlayerSelector } from "../player-controller";
import { useEditorActions } from "../use-editor-actions";

const r4 = (v: number) => Math.round(v * 10000) / 10000;

/**
 * Text overlays on the live preview, laid out like the ASS burned by FFmpeg (lib/overlay-layout: same font sizes,
 * line breaks, anchors, outline/box/shadow, `*accent*` colours and animation timing). Texts are drawn above the
 * zoomed video (zooms never scale them). Drag a text to move it; drag its corner handle to resize the font.
 */
export function OverlayLayer({ frameW, frameH, outW, outH }: { frameW: number; frameH: number; outW: number; outH: number }) {
  const { controller, fonts } = useEditor();
  const draft = useDraft();
  const overlays = draft.overlays;
  const layouts = useMemo(() => {
    const m = new Map<string, OverlayLayout>();
    for (const o of overlays) m.set(o.id, layoutOverlay(o.text, o.style, outW));
    return m;
  }, [overlays, outW]);
  // re-render when the set of visible overlays (or a typewriter's revealed count) changes
  const key = usePlayerSelector(controller, (c) => {
    const t = c.time;
    let k = "";
    for (const o of overlays) {
      if (t >= o.start && t < o.end) {
        k += o.id;
        if (o.animation === "typewriter") {
          const lay = layouts.get(o.id);
          k += `:${lay ? overlayAnimState(o, t, outW, visibleCharCount(lay)).visibleChars : 0}`;
        }
        k += "|";
      }
    }
    return k;
  });
  const visibleIds = new Set(key.split("|").map((part) => part.split(":")[0]));
  const visible = overlays.filter((o) => visibleIds.has(o.id));
  return (
    <div className="pointer-events-none absolute inset-0 z-10" data-overlay-layer="">
      {visible.map((o) => (
        <OverlayItem
          key={o.id}
          overlay={o}
          layout={layouts.get(o.id) as OverlayLayout}
          frameW={frameW}
          frameH={frameH}
          outW={outW}
          outH={outH}
          fonts={fonts}
        />
      ))}
    </div>
  );
}

function OverlayItem({
  overlay: o,
  layout,
  frameW,
  frameH,
  outW,
  outH,
  fonts,
}: {
  overlay: TextOverlay;
  layout: OverlayLayout;
  frameW: number;
  frameH: number;
  outW: number;
  outH: number;
  fonts: FontInfo[];
}) {
  const { controller, store, ui } = useEditor();
  const actions = useEditorActions();
  const animRef = useRef<HTMLDivElement>(null);
  const st = o.style;
  const k = frameW / outW; // output px → frame px
  const kOut = outW / 1080; // style px (1080-wide) → output px
  const size = layout.fontSize;
  const nVisible = visibleCharCount(layout);
  const selected = ui.selection?.kind === "overlay" && ui.selection.id === o.id;

  // anchor (output px) exactly like overlay_event: \an5 at (x, y); left/right alignment moves the anchor
  let ax = Math.round(o.x * outW);
  const ay = Math.round(o.y * outH);
  let translate = "-50%";
  let origin = "50% 50%";
  if (st.align === "left") {
    ax = Math.round(o.x * outW - layout.blockWidth / 2);
    translate = "0%";
    origin = "0% 50%";
  } else if (st.align === "right") {
    ax = Math.round(o.x * outW + layout.blockWidth / 2);
    translate = "-100%";
    origin = "100% 50%";
  }

  // per-frame animation (opacity / pop scale / slide)
  useEffect(() => {
    const el = animRef.current;
    if (!el) return;
    return controller.onFrame((t) => {
      const s = overlayAnimState(o, t, outW, nVisible);
      el.style.opacity = String(s.opacity);
      el.style.transform = `translateY(${s.dy * k}px) scale(${s.scale})`;
    });
  }, [controller, o, outW, nVisible, k]);

  const resolved = resolveFontFace(st.font_family, st.font_weight, fonts);
  const boxed = !!st.box_color;
  const outline = st.outline_width * kOut * k;
  const shadow = st.shadow_depth * kOut * k;
  const pad = Math.max(2, size * OVERLAY_BOX_PAD) * k;
  const lineCss: CSSProperties = {
    fontFamily: cssFontStack(st.font_family),
    fontWeight: resolved.weight,
    fontSize: size * libassEmScale(st.font_family) * k,
    lineHeight: `${size * OVERLAY_LINE_HEIGHT * k}px`,
    color: st.text_color,
    whiteSpace: "pre",
    fontKerning: "normal",
  };
  if (boxed) {
    lineCss.backgroundColor = hexToRgba(st.box_color as string, st.box_opacity);
    lineCss.padding = `0 ${pad}px`;
    lineCss.boxShadow = `0 0 0 ${pad}px ${hexToRgba(st.box_color as string, st.box_opacity)}${shadow > 0 ? `, ${shadow + pad}px ${shadow + pad}px 0 rgba(0,0,0,0.5)` : ""}`;
  } else {
    if (outline > 0) {
      lineCss.WebkitTextStroke = `${outline * 2}px ${st.outline_color}`;
      lineCss.paintOrder = "stroke fill";
    }
    if (shadow > 0) lineCss.filter = `drop-shadow(${shadow}px ${shadow}px 0 ${hexToRgba("#000000", SHADOW_OPACITY)})`;
  }

  // ------------------------------------------------------------------ drag to move / resize
  const drag = useRef<{
    mode: "move" | "resize";
    x0: number;
    y0: number;
    ox: number;
    oy: number;
    size0: number;
    dist0: number;
    cx: number;
    cy: number;
    release: () => void;
  } | null>(null);

  const begin = (mode: "move" | "resize", e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    controller.pause();
    ui.setSelection({ kind: "overlay", id: o.id });
    const host = (e.currentTarget.closest("[data-overlay-layer]") as HTMLElement | null)?.getBoundingClientRect();
    const cx = (host?.left ?? 0) + o.x * frameW;
    const cy = (host?.top ?? 0) + o.y * frameH;
    drag.current = {
      mode,
      x0: e.clientX,
      y0: e.clientY,
      ox: o.x,
      oy: o.y,
      size0: st.font_size,
      dist0: Math.max(8, Math.hypot(e.clientX - cx, e.clientY - cy)),
      cx,
      cy,
      release: store.suspend(),
    };
  };
  const move = (e: ReactPointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    if (d.mode === "move") {
      const x = Math.min(1, Math.max(0, d.ox + (e.clientX - d.x0) / frameW));
      const y = Math.min(1, Math.max(0, d.oy + (e.clientY - d.y0) / frameH));
      actions.updateOverlay(o.id, { x: r4(x), y: r4(y) });
    } else {
      const dist = Math.hypot(e.clientX - d.cx, e.clientY - d.cy);
      const next = Math.round(Math.min(220, Math.max(16, d.size0 * (dist / d.dist0))));
      actions.patchOverlayStyle(o.id, { font_size: next });
    }
  };
  const end = () => {
    drag.current?.release();
    drag.current = null;
  };

  return (
    <div
      className="absolute"
      style={{ left: ax * k, top: ay * k, transform: `translate(${translate}, -50%)` }}
      data-overlay-id={o.id}
    >
      <div ref={animRef} style={{ transformOrigin: origin }}>
        <div
          role="button"
          tabIndex={-1}
          aria-label={`Text: ${o.text}. Drag to move`}
          className={cn(
            "pointer-events-auto relative cursor-move touch-none select-none",
            selected && "outline-1 outline-offset-4 outline-white/80 outline-dashed",
          )}
          style={{ textAlign: st.align }}
          onPointerDown={(e) => begin("move", e)}
          onPointerMove={move}
          onPointerUp={end}
          onPointerCancel={end}
          onDoubleClick={() => {
            ui.setSelection({ kind: "overlay", id: o.id });
            ui.setTab("text");
            ui.setEditingOverlayId(o.id);
          }}
        >
          {layout.lines.map((line, li) => (
            <div key={li}>
              <span style={lineCss}>
                <LineChars line={line.chars} accent={st.accent_color} text={st.text_color} reveal={revealBefore(layout, li)} visibleChars={o.animation === "typewriter" ? currentVisible(o, controller.time, outW, nVisible) : Infinity} />
              </span>
            </div>
          ))}
          {selected ? (
            <span
              aria-label="Drag to resize the text"
              title="Drag to resize"
              className="absolute -right-3 -bottom-3 size-3 cursor-nwse-resize rounded-sm bg-white ring-2 ring-primary"
              onPointerDown={(e) => begin("resize", e)}
              onPointerMove={move}
              onPointerUp={end}
              onPointerCancel={end}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** Non-space characters before line `li` (typewriter reveal index). */
function revealBefore(layout: OverlayLayout, li: number): number {
  let n = 0;
  for (let i = 0; i < li; i++) for (const c of layout.lines[i].chars) if (!/\s/u.test(c.ch)) n++;
  return n;
}

function currentVisible(o: TextOverlay, t: number, outW: number, nVisible: number): number {
  return overlayAnimState(o, t, outW, nVisible).visibleChars;
}

function LineChars({
  line,
  accent,
  text,
  reveal,
  visibleChars,
}: {
  line: Array<{ ch: string; accent: boolean }>;
  accent: string;
  text: string;
  reveal: number;
  visibleChars: number;
}) {
  // group consecutive characters with the same accent / visibility into runs
  const runs: Array<{ s: string; accent: boolean; hidden: boolean }> = [];
  let idx = reveal;
  for (const c of line) {
    const space = /\s/u.test(c.ch);
    const hidden = !space && idx >= visibleChars;
    if (!space) idx++;
    const last = runs[runs.length - 1];
    if (last && last.accent === c.accent && last.hidden === hidden) last.s += c.ch;
    else runs.push({ s: c.ch, accent: c.accent, hidden });
  }
  return (
    <>
      {runs.map((r, i) => (
        <Fragment key={i}>
          <span style={{ color: r.accent ? accent : text, visibility: r.hidden ? "hidden" : undefined }}>{r.s}</span>
        </Fragment>
      ))}
    </>
  );
}
