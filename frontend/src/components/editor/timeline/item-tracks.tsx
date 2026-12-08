"use client";

import { Sparkles, X } from "lucide-react";
import { memo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";

import type { SubtitleCue, TextOverlay, ZoomEvent } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { cn } from "@/lib/utils";

import { MIN_ITEM_S } from "../composition";
import { useDraft, useEditor } from "../editor-context";
import { MIN_CUE_S, retimeCue } from "../editor-utils";
import { plainText } from "../overlay-presets";
import { useEditorActions } from "../use-editor-actions";
import type { TimelineCtx } from "./timeline-ctx";
import type { MappedSpan } from "./timeline-utils";

const DRAG_THRESHOLD_PX = 3;

interface Timed {
  id: string | number;
  start: number;
  end: number;
}

interface ItemDrag {
  id: string | number;
  mode: "move" | "start" | "end";
  x0: number;
  start0: number;
  end0: number;
  lo: number;
  hi: number;
  moved: boolean;
  release: () => void;
}

/**
 * Generic lane of timed blocks (output time): drag the body to move, the edges to resize, with snapping.
 * `apply` receives the new bounds during the gesture (one undo step per gesture).
 */
function ItemLane<T extends Timed>({
  ctx,
  items,
  selectedId,
  minLen,
  bounds,
  apply,
  onSelect,
  label,
  blockClass,
  children,
  onDoubleClick,
  editingId,
}: {
  ctx: TimelineCtx;
  items: readonly T[];
  selectedId: string | number | null;
  minLen: number;
  /** allowed [lo, hi] for an item (default [0, total]) */
  bounds?: (item: T) => [number, number];
  apply: (item: T, start: number, end: number) => void;
  onSelect: (item: T) => void;
  label: (item: T) => string;
  blockClass: (item: T, selected: boolean) => string;
  children: (item: T, widthPx: number, selected: boolean) => ReactNode;
  onDoubleClick?: (item: T) => void;
  editingId?: string | number | null;
}) {
  const { store, controller } = useEditor();
  const drag = useRef<ItemDrag | null>(null);
  const byId = (id: string | number) => items.find((i) => i.id === id);

  const begin = (item: T, mode: ItemDrag["mode"], e: ReactPointerEvent<HTMLElement>) => {
    if (e.button !== 0 || editingId === item.id) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    controller.pause();
    const [lo, hi] = bounds?.(item) ?? [0, ctx.total];
    drag.current = { id: item.id, mode, x0: e.clientX, start0: item.start, end0: item.end, lo, hi, moved: false, release: store.suspend() };
    onSelect(item);
  };

  const move = (e: ReactPointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x0;
    if (!d.moved && Math.abs(dx) < DRAG_THRESHOLD_PX) return;
    d.moved = true;
    const item = byId(d.id);
    if (!item) return;
    const dt = dx / ctx.view.pps;
    if (d.mode === "move") {
      const len = d.end0 - d.start0;
      let s = d.start0 + dt;
      const a = ctx.snapOut(s, e.altKey, [d.start0, d.end0]);
      const b = ctx.snapOut(s + len, e.altKey, [d.start0, d.end0]);
      let line: number | null = null;
      if (a !== null && (b === null || Math.abs(a - s) <= Math.abs(b - (s + len)))) {
        s = a;
        line = a;
      } else if (b !== null) {
        s = b - len;
        line = b;
      }
      const v = Math.min(d.hi - len, Math.max(d.lo, s));
      ctx.setSnapLine(line !== null && Math.abs(v - s) < 1e-9 ? line : null);
      apply(item, v, v + len);
    } else {
      const raw = (d.mode === "start" ? d.start0 : d.end0) + dt;
      const sn = ctx.snapOut(raw, e.altKey, [d.start0, d.end0]);
      const t = sn ?? raw;
      const v = d.mode === "start" ? Math.min(d.end0 - minLen, Math.max(d.lo, t)) : Math.max(d.start0 + minLen, Math.min(d.hi, t));
      ctx.setSnapLine(sn !== null && Math.abs(v - sn) < 1e-9 ? sn : null);
      if (d.mode === "start") apply(item, v, d.end0);
      else apply(item, d.start0, v);
    }
  };

  const end = () => {
    const d = drag.current;
    drag.current = null;
    ctx.setSnapLine(null);
    if (!d) return;
    d.release();
    if (!d.moved && d.mode === "move") {
      const item = byId(d.id);
      if (item && (controller.time < item.start || controller.time >= item.end)) controller.seek(item.start);
    }
  };

  return (
    <>
      {items.map((item) => {
        if (item.end < ctx.view.start || item.start > ctx.viewEnd) return null;
        const left = ctx.xOf(item.start);
        const w = Math.max(6, (item.end - item.start) * ctx.view.pps);
        const selected = item.id === selectedId;
        return (
          <div
            key={item.id}
            role="button"
            tabIndex={0}
            aria-pressed={selected}
            aria-label={label(item)}
            title={label(item)}
            className={cn(
              "group/item absolute top-0.5 bottom-0.5 cursor-grab touch-none overflow-hidden rounded-[5px] border text-[10px] whitespace-nowrap outline-none select-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing",
              blockClass(item, selected),
            )}
            style={{ left, width: w }}
            onPointerDown={(e) => begin(item, "move", e)}
            onPointerMove={move}
            onPointerUp={end}
            onPointerCancel={end}
            onDoubleClick={() => onDoubleClick?.(item)}
            onKeyDown={(e: ReactKeyboardEvent<HTMLDivElement>) => {
              if (e.target !== e.currentTarget) return;
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onSelect(item);
                if (onDoubleClick && e.key === "Enter") onDoubleClick(item);
              }
            }}
          >
            {children(item, w, selected)}
            <span
              aria-hidden
              className="absolute inset-y-0 left-0 z-10 w-1.5 cursor-ew-resize touch-none hover:bg-white/45"
              onPointerDown={(e) => begin(item, "start", e)}
              onPointerMove={move}
              onPointerUp={end}
              onPointerCancel={end}
            />
            <span
              aria-hidden
              className="absolute inset-y-0 right-0 z-10 w-1.5 cursor-ew-resize touch-none hover:bg-white/45"
              onPointerDown={(e) => begin(item, "end", e)}
              onPointerMove={move}
              onPointerUp={end}
              onPointerCancel={end}
            />
          </div>
        );
      })}
    </>
  );
}

// ------------------------------------------------------------------------------------------------ text
export function TextTrack({ ctx }: { ctx: TimelineCtx }) {
  const { ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const selectedId = ui.selection?.kind === "overlay" ? ui.selection.id : null;
  return (
    <>
      <ItemLane<TextOverlay>
        ctx={ctx}
        items={draft.overlays}
        selectedId={selectedId}
        minLen={MIN_ITEM_S}
        apply={(o, start, end) => actions.updateOverlay(o.id, { start: Math.round(start * 1000) / 1000, end: Math.round(end * 1000) / 1000 })}
        onSelect={(o) => {
          ui.setSelection({ kind: "overlay", id: o.id });
          ui.setTab("text");
        }}
        onDoubleClick={(o) => ui.setEditingOverlayId(o.id)}
        editingId={ui.editingOverlayId}
        label={(o) => `${o.kind === "hook" ? "Hook" : o.kind === "cta" ? "Call to action" : "Text"}: ${plainText(o.text)} (${formatTimestamp(o.start, { decimals: 1 })}–${formatTimestamp(o.end, { decimals: 1 })})`}
        blockClass={(o, selected) =>
          cn(
            o.kind === "hook" ? "border-amber-300/50 bg-amber-400/20 text-amber-50" : o.kind === "cta" ? "border-emerald-300/50 bg-emerald-400/15 text-emerald-50" : "border-sky-300/50 bg-sky-400/15 text-sky-50",
            selected && "ring-1 ring-white border-white",
          )
        }
      >
        {(o) =>
          ui.editingOverlayId === o.id ? (
            <InlineTextEditor
              value={o.text}
              onCommit={(text) => {
                ui.setEditingOverlayId(null);
                if (text.trim() && text !== o.text) actions.updateOverlay(o.id, { text: text.slice(0, 300) });
              }}
              onCancel={() => ui.setEditingOverlayId(null)}
            />
          ) : (
            <span className="pointer-events-none flex h-full items-center gap-1 px-2 leading-none">
              {o.origin === "ai" ? <Sparkles className="size-2.5 shrink-0" aria-label="AI" /> : null}
              <span className="truncate font-medium">{plainText(o.text)}</span>
            </span>
          )
        }
      </ItemLane>
      {draft.overlays.length === 0 ? <EmptyHint ctx={ctx}>Double-click a text to edit it · add texts from the Text tab</EmptyHint> : null}
    </>
  );
}

function InlineTextEditor({ value, onCommit, onCancel }: { value: string; onCommit: (v: string) => void; onCancel: () => void }) {
  const [text, setText] = useState(value);
  const done = useRef(false);
  return (
    <input
      autoFocus
      aria-label="Edit text"
      value={text}
      maxLength={300}
      onChange={(e) => setText(e.target.value)}
      onPointerDown={(e) => e.stopPropagation()}
      onFocus={(e) => e.currentTarget.select()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") {
          done.current = true;
          onCommit(text);
        } else if (e.key === "Escape") {
          done.current = true;
          onCancel();
        }
      }}
      onBlur={() => {
        if (!done.current) onCommit(text);
      }}
      className="absolute inset-0 z-20 h-full w-full min-w-24 bg-black/90 px-1.5 text-[11px] text-white outline-none ring-1 ring-primary"
    />
  );
}

// ------------------------------------------------------------------------------------------------ zoom
export function ZoomTrack({ ctx }: { ctx: TimelineCtx }) {
  const { ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const selectedId = ui.selection?.kind === "zoom" ? ui.selection.id : null;
  return (
    <>
      <ItemLane<ZoomEvent>
        ctx={ctx}
        items={draft.zooms}
        selectedId={selectedId}
        minLen={MIN_ITEM_S}
        apply={(z, start, end) => actions.updateZoom(z.id, { start: Math.round(start * 1000) / 1000, end: Math.round(end * 1000) / 1000 })}
        onSelect={(z) => {
          ui.setSelection({ kind: "zoom", id: z.id });
          ui.setTab("zoom");
        }}
        label={(z) => `Zoom ${z.scale.toFixed(2)}×${z.origin === "ai" ? " (AI)" : ""} (${formatTimestamp(z.start, { decimals: 1 })}–${formatTimestamp(z.end, { decimals: 1 })})`}
        blockClass={(_z, selected) => cn("border-fuchsia-300/50 bg-fuchsia-500/20 text-fuchsia-50", selected && "ring-1 ring-white border-white")}
      >
        {(z, w, selected) => (
          <span className="pointer-events-none flex h-full items-center gap-1 px-2 leading-none">
            {z.origin === "ai" ? <Sparkles className="size-2.5 shrink-0" aria-label="AI" /> : null}
            {w > 30 ? <span className="font-semibold tabular-nums">{z.scale.toFixed(2)}×</span> : null}
            {selected && w > 60 ? (
              <button
                type="button"
                aria-label="Delete zoom"
                className="pointer-events-auto ml-auto rounded p-0.5 hover:bg-white/20"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  actions.removeZoom(z.id);
                }}
              >
                <X className="size-2.5" aria-hidden />
              </button>
            ) : null}
          </span>
        )}
      </ItemLane>
      {draft.zooms.length === 0 ? <EmptyHint ctx={ctx}>No zooms · add one at the playhead from the Zoom tab</EmptyHint> : null}
    </>
  );
}

// ------------------------------------------------------------------------------------------------ subtitles
export function CuesTrack({ ctx }: { ctx: TimelineCtx }) {
  const { ui } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const track = draft.subtitle_track;
  const cues = track?.cues ?? [];
  if (cues.length === 0) return <EmptyHint ctx={ctx}>No captions</EmptyHint>;
  const sorted = [...cues].sort((a, b) => a.start - b.start);
  return (
    <ItemLane<SubtitleCue>
      ctx={ctx}
      items={cues}
      selectedId={ui.selectedCueId}
      minLen={MIN_CUE_S}
      bounds={(c) => {
        const i = sorted.findIndex((x) => x.id === c.id);
        return [sorted[i - 1]?.end ?? 0, sorted[i + 1]?.start ?? ctx.total];
      }}
      apply={(c, start, end) => {
        const next = retimeCue(c, start, end);
        actions.setTrack((t) => ({ ...t, cues: t.cues.map((x) => (x.id === c.id ? next : x)) }));
      }}
      onSelect={(c) => {
        ui.setSelectedCueId(c.id);
        ui.setTab("subtitles");
      }}
      label={(c) => `Caption: ${c.text}`}
      blockClass={(_c, selected) =>
        cn(
          selected ? "border-primary bg-primary/35 text-white" : "border-primary/40 bg-primary/15 text-violet-100 hover:bg-primary/25",
          !draft.subtitles_enabled && "opacity-40",
        )
      }
    >
      {(c) => <span className="pointer-events-none flex h-full items-center truncate px-1.5">{c.text}</span>}
    </ItemLane>
  );
}

// ------------------------------------------------------------------------------------------------ words
export const WordsLane = memo(function WordsLane({
  words,
  ctx,
  onSeek,
}: {
  words: Array<MappedSpan & { item: { text: string } }>;
  ctx: TimelineCtx;
  onSeek: (t: number) => void;
}) {
  return (
    <>
      {words.map((w, i) => {
        if (w.end < ctx.view.start || w.start > ctx.viewEnd) return null;
        const left = ctx.xOf(w.start);
        const wpx = Math.max(2, (w.end - w.start) * ctx.view.pps);
        return (
          <button
            key={`${w.start}-${i}`}
            type="button"
            tabIndex={-1}
            title={`${w.item.text} · ${formatTimestamp(w.start, { decimals: 2 })}`}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => onSeek(w.start)}
            className="absolute top-0.5 bottom-0.5 overflow-hidden rounded-[3px] bg-white/[0.07] px-0.5 text-left text-[10px] leading-[14px] whitespace-nowrap text-zinc-200 transition-colors hover:bg-white/15"
            style={{ left, width: wpx - 1 }}
          >
            {wpx >= 22 ? w.item.text : null}
          </button>
        );
      })}
    </>
  );
});

function EmptyHint({ ctx, children }: { ctx: TimelineCtx; children: ReactNode }) {
  return (
    <span
      className="pointer-events-none absolute inset-y-0 flex items-center truncate text-[10px] text-muted-foreground"
      style={{ left: Math.max(8, ctx.xOf(0) + 8) }}
    >
      {children}
    </span>
  );
}
