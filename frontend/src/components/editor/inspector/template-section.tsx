"use client";

import { Loader2, Stamp } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useApplyTemplate, useTemplates } from "@/lib/api/hooks-v2";

import { DRAFT_FIELDS } from "../draft-store";
import { useDraft, useEditor } from "../editor-context";
import { Section } from "./fields";

/** Apply a brand template (subtitle style, hook style, framing, transitions, zooms, watermark…) to this clip. */
export function TemplateSection() {
  const { store } = useEditor();
  const draft = useDraft();
  const templatesQ = useTemplates();
  const apply = useApplyTemplate({ silent: true });
  const templates = templatesQ.data ?? [];
  const [chosen, setChosen] = useState<string | null>(null);
  const value = chosen ?? draft.template_id ?? templates.find((t) => t.is_default)?.id ?? templates[0]?.id ?? "";
  const current = templates.find((t) => t.id === draft.template_id);

  const run = async () => {
    if (!value) return;
    const saved = await store.flush();
    if (!saved) {
      toast.error("Save your changes first", { description: store.getState().error?.message });
      return;
    }
    try {
      const [clip] = await apply.mutateAsync({ template_id: value, clip_ids: [store.clipId] });
      if (clip) store.acceptServer(clip, DRAFT_FIELDS, { history: true });
      toast.success("Template applied", { description: "Undo (⌘Z) restores the previous look." });
    } catch (err) {
      toast.error("Couldn't apply the template", { description: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <Section
      title="Brand template"
      description={current ? `Applied: ${current.name}.` : "Subtitle style, hook style, framing, transitions, zooms and watermark in one click."}
    >
      {templatesQ.isPending ? (
        <p className="text-xs text-muted-foreground">Loading templates…</p>
      ) : templates.length === 0 ? (
        <p className="text-xs text-muted-foreground">No templates yet. Create one in Settings → Templates.</p>
      ) : (
        <div className="flex gap-2">
          <Select value={value} onValueChange={setChosen}>
            <SelectTrigger className="min-w-0 flex-1" aria-label="Brand template">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {templates.map((t) => (
                <SelectItem key={t.id} value={t.id}>
                  {t.name}
                  {t.is_default ? " (default)" : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button size="sm" onClick={() => void run()} disabled={!value || apply.isPending}>
            {apply.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Stamp aria-hidden />}
            Apply
          </Button>
        </div>
      )}
    </Section>
  );
}
