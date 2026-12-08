"use client";

import { Info, VolumeX } from "lucide-react";

import { useDraft, useEditor } from "../editor-context";
import { useEditorActions } from "../use-editor-actions";
import { Section, SliderField, SwitchRow } from "./fields";

export function AudioTab() {
  const { store, source } = useEditor();
  const draft = useDraft();
  const actions = useEditorActions();
  const es = draft.export_settings;

  if (!source.hasAudio) {
    return (
      <Section title="Audio">
        <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border px-4 py-8 text-center">
          <VolumeX className="size-5 text-muted-foreground" aria-hidden />
          <p className="text-sm font-medium">This video has no audio track</p>
          <p className="text-xs text-muted-foreground">The export will be silent.</p>
        </div>
      </Section>
    );
  }

  return (
    <div>
      <Section title="Volume" description="Gain applied to the clip's audio in the render.">
        <SliderField
          label="Volume"
          value={Math.round(draft.volume * 100)}
          min={0}
          max={300}
          step={5}
          format={(v) => `${v}%`}
          onChange={(v) => store.update("volume", Math.round(v) / 100)}
        />
        {draft.volume > 1 ? (
          <p className="flex gap-1.5 text-[11px] leading-relaxed text-muted-foreground">
            <Info className="mt-px size-3 shrink-0" aria-hidden />
            The browser can&apos;t play above 100%, so the Live preview stays at 100%. The boost is applied in the
            render: switch the preview to Rendered (after rendering it) to hear the result.
          </p>
        ) : null}
      </Section>

      <Section title="Processing">
        <SwitchRow
          label="Normalize loudness"
          description="Evens out the level to −14 LUFS, the target of TikTok, Reels and Shorts."
          checked={es.normalize_audio}
          onCheckedChange={(v) => actions.patchExport({ normalize_audio: v })}
        />
        <SwitchRow
          label="Remove silences"
          description="Cuts pauses longer than the threshold from the render (captions are retimed). The live preview still plays them."
          checked={es.remove_silences}
          onCheckedChange={(v) => actions.patchExport({ remove_silences: v })}
        />
        {es.remove_silences ? (
          <SliderField
            label="Minimum silence"
            value={es.min_silence_s}
            min={0.2}
            max={5}
            step={0.1}
            format={(v) => `${v.toFixed(1)} s`}
            onChange={(v) => actions.patchExport({ min_silence_s: Math.round(v * 10) / 10 })}
          />
        ) : null}
      </Section>
    </div>
  );
}
