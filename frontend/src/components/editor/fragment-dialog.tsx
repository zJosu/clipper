"use client";

import { CornerDownLeft, CornerDownRight, Search, SquarePlus } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { formatTimestamp } from "@/lib/format";
import { workToOriginal } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { MIN_SEGMENT_S } from "./composition";
import { useDraft, useEditor } from "./editor-context";
import { TimeField } from "./inspector/fields";
import { useEditorActions } from "./use-editor-actions";

/**
 * "Add fragment": pick a range of the SOURCE (its own player, or transcript sentences — click one, Shift+click to
 * extend) and insert it as a new segment after the selected segment or at the end of the clip.
 */
export function FragmentDialog() {
  const { ui, controller } = useEditor();
  const open = ui.fragmentOpen;
  useEffect(() => {
    if (open) controller.pause();
  }, [open, controller]);
  return (
    <Dialog open={open} onOpenChange={ui.setFragmentOpen}>
      <DialogContent className="max-h-[92svh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Add a fragment</DialogTitle>
          <DialogDescription>
            Choose a part of the source video — play it and mark in / out, or pick sentences from the transcript.
          </DialogDescription>
        </DialogHeader>
        {open ? <FragmentPicker onDone={() => ui.setFragmentOpen(false)} /> : null}
      </DialogContent>
    </Dialog>
  );
}

function FragmentPicker({ onDone }: { onDone: () => void }) {
  const { source, transcript, ui, project } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const videoRef = useRef<HTMLVideoElement>(null);
  const [now, setNow] = useState(0);
  const segs = draft.segments;
  const selectedSeg = ui.selection?.kind === "segment" ? segs.find((s) => s.id === ui.selection?.id) : undefined;
  const lastSeg = selectedSeg ?? segs[segs.length - 1];
  // default range: the 5 s right after the selected (or last) segment
  const [range, setRange] = useState(() => {
    const start = Math.min(lastSeg ? lastSeg.end : 0, Math.max(0, source.duration - 1));
    return { start, end: Math.min(source.duration, start + 5) };
  });
  const [anchor, setAnchor] = useState<number | null>(null);
  const [where, setWhere] = useState<"after" | "end">(selectedSeg ? "after" : "end");
  const [query, setQuery] = useState("");
  const whereId = useId();

  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    const onTime = () => setNow(v.currentTime);
    const onMeta = () => {
      v.currentTime = range.start;
    };
    v.addEventListener("timeupdate", onTime);
    v.addEventListener("seeked", onTime);
    if (v.readyState >= 1) onMeta();
    else v.addEventListener("loadedmetadata", onMeta, { once: true });
    return () => {
      v.removeEventListener("timeupdate", onTime);
      v.removeEventListener("seeked", onTime);
    };
    // only on mount: the range is edited afterwards
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const sentences = useMemo(() => {
    const list = transcript?.segments ?? [];
    const q = query.trim().toLowerCase();
    return list
      .map((s, i) => ({ i, start: s.start, end: s.end, text: s.text.trim() }))
      .filter((s) => s.text && (!q || s.text.toLowerCase().includes(q)));
  }, [transcript, query]);

  const seek = (t: number) => {
    const v = videoRef.current;
    if (v) v.currentTime = Math.min(source.duration, Math.max(0, t));
  };

  const pickSentence = (s: { i: number; start: number; end: number }, extend: boolean) => {
    if (extend && anchor !== null) {
      const all = transcript?.segments ?? [];
      const a = all[Math.min(anchor, s.i)];
      const b = all[Math.max(anchor, s.i)];
      setRange({ start: a.start, end: b.end });
    } else {
      setAnchor(s.i);
      setRange({ start: s.start, end: s.end });
    }
    seek(s.start);
  };

  const len = range.end - range.start;
  const valid = len >= MIN_SEGMENT_S && range.start >= 0 && range.end <= source.duration + 0.05;
  const used = (t: number) => segs.some((s) => s.start <= t && t < s.end);
  const pct = (t: number) => `${(Math.min(source.duration, Math.max(0, t)) / Math.max(1e-6, source.duration)) * 100}%`;
  const orig = (t: number) => workToOriginal(t, project.source_ranges);
  const hasRanges = project.source_ranges.length > 0;

  const add = () => {
    if (!valid) return;
    if (actions.insertFragment(range, where === "after" && selectedSeg ? selectedSeg.id : null)) onDone();
  };

  return (
    <div className="grid gap-4 md:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
      <div className="space-y-3">
        <video
          ref={videoRef}
          src={source.url}
          controls
          data-solo-playback=""
          playsInline
          preload="auto"
          className="aspect-video w-full rounded-md bg-black"
          aria-label="Source video for picking a fragment"
        />
        {/* whole source: segments already used + chosen range + current time */}
        <div
          className="relative h-3 cursor-pointer rounded-full bg-white/[0.07]"
          onPointerDown={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            seek(((e.clientX - r.left) / r.width) * source.duration);
          }}
          aria-hidden
        >
          {segs.map((s) => (
            <div key={s.id} className="absolute inset-y-0 bg-violet-500/35" style={{ left: pct(s.start), width: `calc(${pct(s.end)} - ${pct(s.start)})` }} />
          ))}
          <div
            className="absolute -inset-y-0.5 rounded-sm border-2 border-sky-400 bg-sky-400/25"
            style={{ left: pct(range.start), width: `calc(${pct(range.end)} - ${pct(range.start)})` }}
          />
          <div className="absolute -inset-y-1 w-0.5 bg-white" style={{ left: pct(now) }} />
        </div>
        <p className="text-[11px] text-muted-foreground">
          <span className="mr-2 inline-block size-2 rounded-sm bg-violet-500/60 align-middle" /> already in the clip
          <span className="mr-2 ml-3 inline-block size-2 rounded-sm bg-sky-400 align-middle" /> new fragment
        </p>
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <TimeField
              label="In"
              value={range.start}
              validate={(t) => (t < 0 ? "Must be ≥ 0:00" : range.end - t < MIN_SEGMENT_S ? "Must be before the out point" : null)}
              onCommit={(t) => setRange((r) => ({ ...r, start: t }))}
            />
            <Button variant="ghost" size="xs" className="w-full text-muted-foreground" onClick={() => setRange((r) => ({ start: Math.min(now, r.end - MIN_SEGMENT_S), end: r.end }))}>
              <CornerDownRight aria-hidden /> Set at current time
            </Button>
          </div>
          <div className="space-y-1.5">
            <TimeField
              label="Out"
              value={range.end}
              validate={(t) => (t > source.duration + 0.05 ? "After the end of the video" : t - range.start < MIN_SEGMENT_S ? "Must be after the in point" : null)}
              onCommit={(t) => setRange((r) => ({ ...r, end: t }))}
            />
            <Button variant="ghost" size="xs" className="w-full text-muted-foreground" onClick={() => setRange((r) => ({ start: r.start, end: Math.max(now, r.start + MIN_SEGMENT_S) }))}>
              <CornerDownLeft aria-hidden /> Set at current time
            </Button>
          </div>
        </div>
        <p className="text-xs text-muted-foreground tabular-nums" aria-live="polite">
          Fragment {formatTimestamp(range.start, { decimals: 2 })} – {formatTimestamp(range.end, { decimals: 2 })} ·{" "}
          {formatTimestamp(Math.max(0, len), { decimals: 2, forceDecimals: true })}
          {hasRanges ? ` · original ${formatTimestamp(orig(range.start), { decimals: 1 })}` : ""}
          {used(range.start) ? " · overlaps footage already in the clip" : ""}
        </p>
      </div>

      <div className="flex min-h-0 flex-col gap-2">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search the transcript" className="h-8 pl-8 text-xs" aria-label="Search the transcript" />
        </div>
        <ul className="max-h-72 min-h-32 flex-1 space-y-0.5 overflow-y-auto rounded-md border border-border p-1" aria-label="Transcript sentences">
          {sentences.length === 0 ? (
            <li className="p-3 text-xs text-muted-foreground">{transcript ? "No sentence matches." : "This video has no transcript."}</li>
          ) : (
            sentences.map((s) => {
              const inRange = s.start >= range.start - 1e-6 && s.end <= range.end + 1e-6;
              return (
                <li key={s.i}>
                  <button
                    type="button"
                    onClick={(e) => pickSentence(s, e.shiftKey)}
                    className={cn(
                      "flex w-full gap-2 rounded px-2 py-1 text-left text-xs transition-colors hover:bg-white/5",
                      inRange && "bg-sky-400/15 text-foreground",
                      used(s.start) && !inRange && "text-muted-foreground",
                    )}
                  >
                    <span className="shrink-0 font-mono text-[10px] text-muted-foreground tabular-nums">{formatTimestamp(s.start, { decimals: 0 })}</span>
                    <span className="min-w-0">{s.text}</span>
                  </button>
                </li>
              );
            })
          )}
        </ul>
        <p className="text-[11px] text-muted-foreground">Click a sentence to use it · Shift+click to extend the range.</p>
      </div>

      <DialogFooter className="flex-col gap-3 sm:flex-row sm:items-center sm:justify-between md:col-span-2">
        <div className="space-y-1.5">
          <Label id={whereId} className="text-xs text-muted-foreground">
            Insert
          </Label>
          <RadioGroup value={where} onValueChange={(v) => setWhere(v as "after" | "end")} aria-labelledby={whereId} className="flex gap-4">
            <label className={cn("flex items-center gap-2 text-xs", !selectedSeg && "opacity-50")}>
              <RadioGroupItem value="after" disabled={!selectedSeg} />
              After segment {selectedSeg ? segs.indexOf(selectedSeg) + 1 : "(select one)"}
            </label>
            <label className="flex items-center gap-2 text-xs">
              <RadioGroupItem value="end" />
              At the end
            </label>
          </RadioGroup>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" onClick={onDone}>
            Cancel
          </Button>
          <Button onClick={add} disabled={!valid}>
            <SquarePlus aria-hidden /> Add fragment
          </Button>
        </div>
      </DialogFooter>
    </div>
  );
}
