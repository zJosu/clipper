"use client";

import { Combine, Download, Languages, Loader2, Plus, RefreshCw, Scissors, Trash2 } from "lucide-react";
import { memo, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { subtitlesUrl } from "@/lib/api/client";
import { useRegenerateSubtitles } from "@/lib/api/hooks";
import type { SubtitleCue } from "@/lib/api/types";
import { activeCue } from "@/lib/subtitle-render";
import { cn } from "@/lib/utils";

import { useDraft, useEditor } from "../editor-context";
import { cueTimeError, editCueText, mergeCues, newCueAt, nextCueId, retimeCue, splitCue } from "../editor-utils";
import { usePlayerSelector } from "../player-controller";
import { useEditorActions } from "../use-editor-actions";
import { Section, SwitchRow, TimeField } from "./fields";

export const LANGUAGES: Array<{ code: string; label: string }> = [
  { code: "en", label: "English" },
  { code: "es", label: "Spanish" },
  { code: "pt", label: "Portuguese" },
  { code: "fr", label: "French" },
  { code: "de", label: "German" },
  { code: "it", label: "Italian" },
  { code: "nl", label: "Dutch" },
  { code: "pl", label: "Polish" },
  { code: "tr", label: "Turkish" },
  { code: "ru", label: "Russian" },
  { code: "uk", label: "Ukrainian" },
  { code: "ar", label: "Arabic" },
  { code: "hi", label: "Hindi" },
  { code: "ja", label: "Japanese" },
  { code: "ko", label: "Korean" },
  { code: "zh", label: "Chinese" },
  { code: "id", label: "Indonesian" },
];

export function languageLabel(code: string | null | undefined): string {
  if (!code) return "Unknown";
  const base = code.split("-")[0].toLowerCase();
  return LANGUAGES.find((l) => l.code === base)?.label ?? code.toUpperCase();
}

export function SubtitlesTab() {
  const { store, ui, controller, project } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const regen = useRegenerateSubtitles({ silent: true });
  const [target, setTarget] = useState<string>("es");
  const [translateOpen, setTranslateOpen] = useState(false);
  const [confirmRegen, setConfirmRegen] = useState(false);
  const track = draft.subtitle_track;
  const cues = track?.cues ?? [];
  const clipDur = draft.end - draft.start;
  const busy = regen.isPending;

  const run = async (language: string | null) => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const clip = await regen.mutateAsync({ id: store.clipId, language });
      store.acceptServer(clip, ["subtitle_track"]);
      setTranslateOpen(false);
      setConfirmRegen(false);
      toast.success(language ? `Subtitles translated to ${languageLabel(language)}` : "Subtitles regenerated from the transcript");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(language ? "Translation failed" : "Couldn't regenerate subtitles", { description: msg });
    }
  };

  const download = async (format: "srt" | "ass") => {
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    window.location.assign(subtitlesUrl(store.clipId, format));
  };

  const addAtPlayhead = () => {
    const at = Math.max(0, controller.time - draft.start);
    const cue = newCueAt(cues, Math.round(at * 1000) / 1000, clipDur);
    if (!cue) {
      toast.error("No room for a caption here", { description: "Move the playhead to a gap between captions." });
      return;
    }
    actions.setTrack((t) => ({ ...t, cues: [...t.cues, cue] }));
    ui.setSelectedCueId(cue.id);
  };

  return (
    <div>
      <Section title="Subtitles">
        <SwitchRow
          label="Show subtitles"
          description="Burned into the preview and, if enabled in Export, into the MP4."
          checked={draft.subtitles_enabled}
          onCheckedChange={(v) => store.update("subtitles_enabled", v)}
        />
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <Badge variant="outline" className="text-[10px]">
            {languageLabel(track?.language ?? project.transcript_language)}
          </Badge>
          {track?.translated_from ? (
            <Badge variant="outline" className="text-[10px]">
              translated from {languageLabel(track.translated_from)}
            </Badge>
          ) : null}
          {track?.edited ? (
            <Badge variant="outline" className="border-primary/40 text-[10px] text-primary">
              edited by hand
            </Badge>
          ) : null}
          <span className="text-muted-foreground">
            {cues.length} caption{cues.length === 1 ? "" : "s"}
          </span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {track?.edited && !confirmRegen ? (
            <Button size="sm" variant="outline" onClick={() => setConfirmRegen(true)} disabled={busy}>
              <RefreshCw aria-hidden /> Regenerate
            </Button>
          ) : (
            <Button size="sm" variant={confirmRegen ? "destructive" : "outline"} onClick={() => void run(null)} disabled={busy}>
              {busy && !translateOpen ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}
              {confirmRegen ? "Discard edits & regenerate" : "Regenerate from transcript"}
            </Button>
          )}
          <Popover open={translateOpen} onOpenChange={setTranslateOpen}>
            <PopoverTrigger asChild>
              <Button size="sm" variant="outline" disabled={busy || cues.length === 0}>
                <Languages aria-hidden /> Translate to…
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="w-64 space-y-3">
              <div>
                <p className="text-sm font-medium">Translate subtitles</p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  The local LLM translates each caption and keeps its timing. Per-word highlight is turned off for
                  translated captions; manual edits are replaced.
                </p>
              </div>
              <Select value={target} onValueChange={setTarget}>
                <SelectTrigger className="w-full" aria-label="Target language">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {LANGUAGES.map((l) => (
                    <SelectItem key={l.code} value={l.code}>
                      {l.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button className="w-full" onClick={() => void run(target)} disabled={busy}>
                {busy ? <Loader2 className="animate-spin" aria-hidden /> : <Languages aria-hidden />}
                {busy ? "Translating…" : `Translate to ${languageLabel(target)}`}
              </Button>
            </PopoverContent>
          </Popover>
        </div>
        {confirmRegen ? (
          <p className="text-[11px] text-muted-foreground">
            Your manual caption edits will be replaced.{" "}
            <button type="button" className="text-foreground underline underline-offset-2" onClick={() => setConfirmRegen(false)}>
              Keep them
            </button>
          </p>
        ) : null}
        <div className="flex gap-1.5">
          <Button size="xs" variant="ghost" className="text-muted-foreground" onClick={() => void download("srt")} disabled={cues.length === 0}>
            <Download aria-hidden /> SRT
          </Button>
          <Button size="xs" variant="ghost" className="text-muted-foreground" onClick={() => void download("ass")} disabled={cues.length === 0}>
            <Download aria-hidden /> ASS (styled)
          </Button>
        </div>
      </Section>

      <Section
        title="Captions"
        description="Edit text and timing (clip time). Drag caption edges on the timeline to retime them."
        action={
          <Button size="xs" variant="outline" onClick={addAtPlayhead}>
            <Plus aria-hidden /> Add at playhead
          </Button>
        }
      >
        {cues.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-muted-foreground">
            {project.has_speech === false
              ? "No speech was detected in this video. Add captions by hand at the playhead."
              : "No captions yet. Regenerate them from the transcript or add one at the playhead."}
          </p>
        ) : (
          <>
            {draft.subtitle_style.highlight_mode !== "none" && cues.some((c) => c.words.length === 0) ? (
              <p className="text-[11px] text-muted-foreground">
                Captions without word timing (translated or retyped with a different word count) are shown without the
                active-word highlight.
              </p>
            ) : null}
            <CueList />
          </>
        )}
      </Section>
    </div>
  );
}

function CueList() {
  const { ui, controller } = useEditor();
  const draft = useDraft();
  const track = draft.subtitle_track;
  const cues = track?.cues ?? [];
  const clipStart = draft.start;
  const activeId = usePlayerSelector(controller, (c) => activeCue(track, c.time - clipStart)?.id ?? -1);
  const listRef = useRef<HTMLOListElement>(null);

  // reveal the selected caption (e.g. picked on the timeline)
  useEffect(() => {
    if (ui.selectedCueId === null) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-cue-id="${ui.selectedCueId}"]`);
    el?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [ui.selectedCueId]);

  return (
    <ol ref={listRef} className="space-y-1.5">
      {cues.map((cue, i) => (
        <CueRow
          key={cue.id}
          cue={cue}
          index={i}
          next={cues[i + 1] ?? null}
          active={cue.id === activeId}
          selected={cue.id === ui.selectedCueId}
        />
      ))}
    </ol>
  );
}

const CueRow = memo(function CueRow({
  cue,
  index,
  next,
  active,
  selected,
}: {
  cue: SubtitleCue;
  index: number;
  next: SubtitleCue | null;
  active: boolean;
  selected: boolean;
}) {
  const { ui, controller, store } = useEditor();
  const actions = useEditorActions();
  // read the latest draft at call time (the row is memoized on its own cue)
  const fresh = () => {
    const d = store.getState().draft;
    return { clipStart: d.start, clipDur: d.end - d.start, cues: d.subtitle_track?.cues ?? [] };
  };

  const setCue = (fn: (c: SubtitleCue) => SubtitleCue) =>
    actions.setTrack((t) => ({ ...t, cues: t.cues.map((c) => (c.id === cue.id ? fn(c) : c)) }));

  const split = () => {
    const { clipStart, cues } = fresh();
    const at = controller.time - clipStart;
    const inside = at > cue.start && at < cue.end;
    const parts = splitCue(cue, inside ? at : (cue.start + cue.end) / 2, nextCueId(cues));
    if (!parts) {
      toast.error("Can't split this caption", { description: "It needs at least two words and 0.2 s of length." });
      return;
    }
    actions.setTrack((t) => ({ ...t, cues: t.cues.flatMap((c) => (c.id === cue.id ? parts : [c])) }));
  };

  return (
    <li
      data-cue-id={cue.id}
      className={cn(
        "group rounded-lg border p-2 transition-colors duration-150",
        selected ? "border-primary/60 bg-primary/[0.07]" : active ? "border-white/15 bg-white/[0.04]" : "border-border bg-surface-2/30",
      )}
      onFocusCapture={() => ui.setSelectedCueId(cue.id)}
    >
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => {
            ui.setSelectedCueId(cue.id);
            controller.pause();
            controller.seek(fresh().clipStart + cue.start);
          }}
          className={cn(
            "flex h-7 w-6 shrink-0 items-center justify-center rounded text-[10px] font-semibold tabular-nums",
            active ? "bg-primary-solid text-primary-foreground" : "bg-white/5 text-muted-foreground hover:text-foreground",
          )}
          title="Go to caption"
        >
          {index + 1}
        </button>
        <TimeField
          compact
          value={cue.start}
          className="w-[84px]"
          validate={(t) => cueTimeError(fresh().cues, cue.id, t, cue.end, fresh().clipDur)}
          onCommit={(t) => setCue((c) => retimeCue(c, t, c.end))}
        />
        <span className="text-[10px] text-muted-foreground">→</span>
        <TimeField
          compact
          value={cue.end}
          className="w-[84px]"
          validate={(t) => cueTimeError(fresh().cues, cue.id, cue.start, t, fresh().clipDur)}
          onCommit={(t) => setCue((c) => retimeCue(c, c.start, t))}
        />
        <div className="ml-auto flex items-center opacity-70 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
          <Button variant="ghost" size="icon-xs" aria-label="Split caption (at the playhead when inside it)" title="Split" onClick={split}>
            <Scissors aria-hidden />
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label="Merge with next caption"
            title="Merge with next"
            disabled={!next}
            onClick={() =>
              next &&
              actions.setTrack((t) => ({
                ...t,
                cues: t.cues.filter((c) => c.id !== next.id).map((c) => (c.id === cue.id ? mergeCues(cue, next) : c)),
              }))
            }
          >
            <Combine aria-hidden />
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label="Delete caption"
            title="Delete"
            onClick={() => actions.setTrack((t) => ({ ...t, cues: t.cues.filter((c) => c.id !== cue.id) }))}
          >
            <Trash2 aria-hidden />
          </Button>
        </div>
      </div>
      <Textarea
        value={cue.text}
        rows={1}
        onChange={(e) => setCue((c) => editCueText(c, e.target.value))}
        aria-label={`Caption ${index + 1} text`}
        className="mt-1.5 min-h-8 resize-none border-transparent bg-transparent px-1.5 py-1 text-sm shadow-none focus-visible:border-input dark:bg-transparent"
      />
    </li>
  );
});
