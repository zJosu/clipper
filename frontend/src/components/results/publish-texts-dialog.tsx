"use client";

import { AlertTriangle, Loader2, Save, PencilLine } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";

import { CopyButton } from "@/components/processing/copy-button";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useGenerateClipPublishTexts, useSaveClipPublishTexts } from "@/lib/api/hooks";
import type { ClipRead, PlatformText, PublishTexts } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import {
  allWithinLimits,
  captionWithHashtags,
  checkLimits,
  emptyPublishTexts,
  formatHashtags,
  parseHashtags,
  PLATFORM_LIMITS,
  PLATFORMS,
  type Platform,
} from "./publish-texts";

function Counter({ value, max, label }: { value: number; max: number | null; label: string }) {
  const over = max !== null && value > max;
  return (
    <span
      className={cn("text-[11px] tabular-nums", over ? "font-medium text-destructive" : "text-muted-foreground")}
      aria-label={`${label} length: ${value}${max !== null ? ` of ${max}` : ""} characters`}
    >
      {value}
      {max !== null ? `/${max}` : ""}
    </span>
  );
}

function PlatformFields({
  platform,
  value,
  onChange,
  disabled,
}: {
  platform: Platform;
  value: PlatformText;
  onChange: (v: PlatformText) => void;
  disabled?: boolean;
}) {
  const ids = { title: useId(), caption: useId(), tags: useId() };
  const lim = PLATFORM_LIMITS[platform];
  const check = checkLimits(platform, value);
  const [tagsText, setTagsText] = useState(() => formatHashtags(value.hashtags));
  const full = captionWithHashtags(value);

  return (
    <div className="space-y-4">
      {lim.title !== null ? (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <label htmlFor={ids.title} className="text-xs font-medium text-muted-foreground">
              Title
            </label>
            <div className="flex items-center gap-1">
              <Counter value={check.titleLength} max={lim.title} label="Title" />
              <CopyButton text={value.title} />
            </div>
          </div>
          <Input
            id={ids.title}
            value={value.title}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, title: e.target.value })}
            aria-invalid={check.titleOver || undefined}
          />
        </div>
      ) : null}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={ids.caption} className="text-xs font-medium text-muted-foreground">
            {platform === "youtube" ? "Description" : "Caption"}
          </label>
          <Counter value={check.captionLength} max={lim.caption} label="Caption with hashtags" />
        </div>
        <Textarea
          id={ids.caption}
          value={value.caption}
          disabled={disabled}
          rows={5}
          onChange={(e) => onChange({ ...value, caption: e.target.value })}
          aria-invalid={check.captionOver || undefined}
          className="min-h-28 resize-y"
        />
      </div>
      <div className="space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={ids.tags} className="text-xs font-medium text-muted-foreground">
            Hashtags
          </label>
          <span
            className={cn("text-[11px] tabular-nums", check.hashtagsOver ? "font-medium text-destructive" : "text-muted-foreground")}
          >
            {check.hashtagCount}
            {lim.hashtags !== null ? `/${lim.hashtags}` : ""} tags
          </span>
        </div>
        <Input
          id={ids.tags}
          value={tagsText}
          disabled={disabled}
          placeholder="#shorts #topic"
          onChange={(e) => {
            setTagsText(e.target.value);
            onChange({ ...value, hashtags: parseHashtags(e.target.value) });
          }}
          onBlur={() => setTagsText(formatHashtags(value.hashtags))}
          aria-invalid={check.hashtagsOver || undefined}
        />
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-3">
        <span className="mr-auto text-[11px] text-muted-foreground">Caption and hashtags are copied together.</span>
        <CopyButton text={full} label={platform === "youtube" ? "Copy description" : "Copy caption"} variant="outline" size="sm" />
      </div>
    </div>
  );
}

/** Per-clip publish texts: YouTube / TikTok / Instagram tabs, AI generation, editable fields with limits. */
export function PublishTextsDialog({
  clip,
  open,
  onOpenChange,
}: {
  clip: ClipRead;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const initial = clip.publish ?? emptyPublishTexts(clip.subtitle_track?.language ?? null);
  const [draft, setDraft] = useState<PublishTexts>(initial);
  const [baseline, setBaseline] = useState(() => JSON.stringify(initial));
  const [tab, setTab] = useState<Platform>("youtube");
  const [extra, setExtra] = useState("");
  // remount fields after generation so local hashtag text follows the new values
  const [version, setVersion] = useState(0);
  const generate = useGenerateClipPublishTexts({ silent: true });
  const save = useSaveClipPublishTexts({ silent: true });
  const dirty = JSON.stringify(draft) !== baseline;
  const busy = generate.isPending || save.isPending;
  const extraId = useId();

  const runGenerate = () =>
    generate.mutate(
      { id: clip.id, body: { extra_instructions: extra.trim() } },
      {
        onSuccess: (c) => {
          const next = c.publish ?? emptyPublishTexts();
          setDraft(next);
          setBaseline(JSON.stringify(next));
          setVersion((v) => v + 1);
          toast.success("Publish texts generated");
        },
      },
    );

  const runSave = () =>
    save.mutate(
      { id: clip.id, publish: draft },
      {
        onSuccess: (c) => {
          const next = c.publish ?? draft;
          setDraft(next);
          setBaseline(JSON.stringify(next));
          toast.success("Publish texts saved");
        },
      },
    );

  const error = generate.error ?? save.error;

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Publish texts</DialogTitle>
          <DialogDescription className="line-clamp-2">
            Titles, captions and hashtags for “{clip.title}”.{" "}
            {draft.generated ? (draft.edited ? "Generated with AI and edited." : "Generated with AI.") : null}
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2/30 p-3 sm:flex-row sm:items-end">
          <div className="min-w-0 flex-1 space-y-1">
            <label htmlFor={extraId} className="text-xs font-medium text-muted-foreground">
              Extra instructions for the AI <span className="font-normal">(optional)</span>
            </label>
            <Input
              id={extraId}
              value={extra}
              maxLength={1000}
              disabled={busy}
              onChange={(e) => setExtra(e.target.value)}
              placeholder="e.g. Casual tone, mention the channel name"
            />
          </div>
          <Button variant="secondary" onClick={runGenerate} disabled={busy}>
            {generate.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <PencilLine aria-hidden />}
            {generate.isPending ? "Generating…" : draft.generated || dirty ? "Regenerate with AI" : "Generate with AI"}
          </Button>
        </div>
        {generate.isPending ? (
          <p className="text-[11px] text-muted-foreground" role="status">
            The local language model is writing the texts; this can take up to a minute.
          </p>
        ) : dirty && draft.generated ? (
          <p className="text-[11px] text-muted-foreground">Regenerating replaces your unsaved edits.</p>
        ) : null}

        {error ? (
          <p role="alert" className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2 text-xs">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-destructive" aria-hidden />
            {error.message}
          </p>
        ) : null}

        <Tabs value={tab} onValueChange={(v) => setTab(v as Platform)} className="gap-3">
          <TabsList className="w-full">
            {PLATFORMS.map((p) => {
              const c = checkLimits(p.id, draft[p.id]);
              const over = c.titleOver || c.captionOver || c.hashtagsOver;
              return (
                <TabsTrigger key={p.id} value={p.id} className="flex-1">
                  {p.label.split(" ")[0]}
                  {over ? <span className="size-1.5 rounded-full bg-destructive" aria-label="over the limit" /> : null}
                </TabsTrigger>
              );
            })}
          </TabsList>
          {PLATFORMS.map((p) => (
            <TabsContent key={`${p.id}-${version}`} value={p.id}>
              <PlatformFields
                platform={p.id}
                value={draft[p.id]}
                disabled={busy}
                onChange={(v) => setDraft((d) => ({ ...d, [p.id]: v }))}
              />
            </TabsContent>
          ))}
        </Tabs>

        <DialogFooter className="items-center gap-2 sm:justify-between">
          <p className="text-[11px] text-muted-foreground">
            {allWithinLimits(draft) ? (dirty ? "Unsaved changes" : "Saved") : "Some texts exceed a platform limit."}
          </p>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={busy}>
              Close
            </Button>
            <Button onClick={runSave} disabled={!dirty || busy}>
              {save.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Save aria-hidden />}
              Save
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
