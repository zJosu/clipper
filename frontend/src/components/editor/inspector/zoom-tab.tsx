"use client";

import { Check, Loader2, Locate, Plus, Sparkles, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useSuggestZooms } from "@/lib/api/hooks-v2";
import type { ZoomEvent } from "@/lib/api/types";
import { formatTimestamp } from "@/lib/format";
import { totalDuration } from "@/lib/timeline";
import { cn } from "@/lib/utils";

import { MIN_ITEM_S } from "../composition";
import { useDraft, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { Section, SliderField, TimeField } from "./fields";

/** Inspector "Zoom": punch-in zooms (list, add at playhead, edit) and AI suggestions to review. */
export function ZoomTab() {
  const { ui, controller } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const zooms = draft.zooms;
  const selected = ui.selection?.kind === "zoom" ? zooms.find((z) => z.id === ui.selection?.id) : undefined;

  return (
    <div>
      <Section
        title="Zooms"
        description="Punch-in zooms on the vertical frame. Texts and captions are never zoomed."
        action={
          <Button size="xs" variant="outline" onClick={() => actions.addZoomAtPlayhead()}>
            <Plus aria-hidden /> At playhead
          </Button>
        }
      >
        {zooms.length === 0 ? (
          <p className="text-xs text-muted-foreground">No zooms. Add one at the playhead (1.25× for 1.5 s) or ask the AI below.</p>
        ) : (
          <ul className="space-y-1" aria-label="Zooms">
            {zooms.map((z) => {
              const sel = z.id === selected?.id;
              return (
                <li key={z.id} className="flex items-center gap-1">
                  <button
                    type="button"
                    aria-pressed={sel}
                    onClick={() => {
                      ui.setSelection({ kind: "zoom", id: z.id });
                      controller.pause();
                      controller.seek(z.start);
                    }}
                    className={cn(
                      "flex min-w-0 flex-1 items-center gap-2 rounded-md border px-2 py-1.5 text-left text-xs transition-colors",
                      sel ? "border-primary/60 bg-primary/[0.08]" : "border-border hover:bg-white/[0.03]",
                    )}
                  >
                    <span className="font-semibold tabular-nums">{z.scale.toFixed(2)}×</span>
                    {z.origin === "ai" ? (
                      <Badge variant="outline" className="gap-1 text-[10px]">
                        <Sparkles className="size-2.5" aria-hidden /> AI
                      </Badge>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-muted-foreground tabular-nums">
                      {formatTimestamp(z.start, { decimals: 1 })}–{formatTimestamp(z.end, { decimals: 1 })}
                    </span>
                  </button>
                  <Button variant="ghost" size="icon-xs" aria-label="Delete zoom" onClick={() => actions.removeZoom(z.id)}>
                    <Trash2 aria-hidden />
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
      </Section>
      {selected ? <ZoomEditor key={selected.id} zoom={selected} /> : null}
      <AiZoomsSection />
    </div>
  );
}

function ZoomEditor({ zoom: z }: { zoom: ZoomEvent }) {
  const draft = useDraft();
  const actions = useEditorActions();
  const total = totalDuration(draft.segments);
  const set = (patch: Partial<ZoomEvent>) => actions.updateZoom(z.id, patch);
  return (
    <Section title="Selected zoom">
      <SliderField label="Scale" value={z.scale} min={1} max={2.5} step={0.01} onChange={(v) => set({ scale: Math.round(v * 100) / 100 })} format={(v) => `${v.toFixed(2)}×`} />
      <SliderField
        label="Ease in / out"
        value={z.ease}
        min={0}
        max={2}
        step={0.05}
        onChange={(v) => set({ ease: Math.round(v * 100) / 100 })}
        format={(v) => `${v.toFixed(2)} s`}
        description="Smooth ramp at each end (limited to half the zoom length)."
      />
      <div className="grid grid-cols-2 gap-3">
        <SliderField label="Center X" value={Math.round(z.x * 100)} min={0} max={100} onChange={(v) => set({ x: v / 100 })} format={(v) => `${v}%`} />
        <SliderField label="Center Y" value={Math.round(z.y * 100)} min={0} max={100} onChange={(v) => set({ y: v / 100 })} format={(v) => `${v}%`} />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <TimeField
          label="Start"
          value={z.start}
          validate={(t) => (t < 0 ? "Must be ≥ 0:00" : z.end - t < MIN_ITEM_S ? "Must be before the end" : null)}
          onCommit={(t) => set({ start: t })}
        />
        <TimeField
          label="End"
          value={z.end}
          validate={(t) => (t > total + 1e-6 ? "After the end of the clip" : t - z.start < MIN_ITEM_S ? "Must be after the start" : null)}
          onCommit={(t) => set({ end: t })}
        />
      </div>
    </Section>
  );
}

function AiZoomsSection() {
  const { store, controller } = useEditor();
  const actions = useEditorActions();
  const suggest = useSuggestZooms({ silent: true });
  const [suggestions, setSuggestions] = useState<ZoomEvent[] | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());

  const run = async () => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const list = await suggest.mutateAsync(store.clipId);
      setSuggestions(list);
      setChecked(new Set(list.map((z) => z.id)));
      if (list.length === 0) toast.info("No zoom suggested", { description: "The AI found no emphasis moment in this clip." });
    } catch (err) {
      toast.error("Couldn't suggest zooms", { description: err instanceof Error ? err.message : String(err) });
    }
  };

  const accept = () => {
    if (!suggestions) return;
    const chosen = suggestions.filter((z) => checked.has(z.id));
    const added = actions.acceptZooms(chosen);
    const skipped = chosen.length - added;
    const msg = `${added} zoom${added === 1 ? "" : "s"} added`;
    if (skipped > 0) toast.info(msg, { description: `${skipped} skipped: they overlap zooms you placed.` });
    else toast.success(msg);
    setSuggestions(null);
  };

  return (
    <Section
      title="AI zooms"
      description="Up to 3 punch-ins at moments of emphasis (loudness peaks, exclamations, numbers, the hook line). Review them before adding."
    >
      <Button variant="secondary" size="sm" className="w-full" onClick={() => void run()} disabled={suggest.isPending}>
        {suggest.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Sparkles aria-hidden />}
        {suggest.isPending ? "Finding moments…" : "Suggest zooms with AI"}
      </Button>
      {suggestions && suggestions.length > 0 ? (
        <div className="space-y-2">
          <ul className="space-y-1" aria-label="Suggested zooms">
            {suggestions.map((z) => (
              <li key={z.id} className="flex items-center gap-2 rounded-md border border-border px-2 py-1.5 text-xs">
                <Checkbox
                  checked={checked.has(z.id)}
                  onCheckedChange={(v) =>
                    setChecked((prev) => {
                      const next = new Set(prev);
                      if (v) next.add(z.id);
                      else next.delete(z.id);
                      return next;
                    })
                  }
                  aria-label={`Keep the zoom at ${formatTimestamp(z.start, { decimals: 1 })}`}
                />
                <span className="font-semibold tabular-nums">{z.scale.toFixed(2)}×</span>
                <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                  {formatTimestamp(z.start, { decimals: 1 })}–{formatTimestamp(z.end, { decimals: 1 })}
                </span>
                <Button
                  variant="ghost"
                  size="icon-xs"
                  className="ml-auto"
                  aria-label="Preview this moment"
                  onClick={() => {
                    controller.seek(z.start);
                    controller.play();
                  }}
                >
                  <Locate aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
          <div className="flex gap-2">
            <Button size="sm" className="flex-1" onClick={accept} disabled={checked.size === 0}>
              <Check aria-hidden /> Add {checked.size} selected
            </Button>
            <Button size="sm" variant="outline" onClick={() => setSuggestions(null)}>
              Discard
            </Button>
          </div>
          <p className="text-[11px] text-muted-foreground">Accepted AI zooms replace previous AI zooms they overlap; yours are kept (suggestions on top of them are skipped).</p>
        </div>
      ) : null}
    </Section>
  );
}
