"use client";

import { Pencil, Sparkles } from "lucide-react";
import { useState } from "react";

import { CopyButton } from "@/components/processing/copy-button";
import { PublishTextsDialog } from "@/components/results/publish-texts-dialog";
import { captionWithHashtags, checkLimits, hasPublishTexts, PLATFORMS } from "@/components/results/publish-texts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

import { useDraftState } from "../editor-context";
import { Section } from "./fields";

/**
 * Inspector "Publish": titles / captions / hashtags per platform for this clip. Generation and editing use the
 * shared PublishTextsDialog (POST /api/clips/{id}/publish-texts, PATCH publish); this tab shows and copies them.
 */
export function PublishTab() {
  const { base, draft } = useDraftState();
  const [open, setOpen] = useState(false);
  const publish = draft.publish;
  const has = hasPublishTexts(publish);
  return (
    <div>
      <Section
        title="Publish texts"
        description="Title, caption and hashtags for YouTube Shorts, TikTok and Instagram Reels."
        action={
          publish?.generated ? (
            <Badge variant="outline" className="gap-1 text-[10px]">
              <Sparkles className="size-2.5" aria-hidden /> {publish.edited ? "AI · edited" : "AI"}
            </Badge>
          ) : null
        }
      >
        <Button size="sm" variant={has ? "outline" : "secondary"} className="w-full" onClick={() => setOpen(true)}>
          {has ? <Pencil aria-hidden /> : <Sparkles aria-hidden />}
          {has ? "Edit or regenerate" : "Generate with AI"}
        </Button>
      </Section>
      {has && publish
        ? PLATFORMS.map((p) => {
            const t = publish[p.id];
            const c = checkLimits(p.id, t);
            const over = c.titleOver || c.captionOver || c.hashtagsOver;
            return (
              <Section
                key={p.id}
                title={p.label}
                action={<CopyButton text={p.id === "youtube" && t.title ? `${t.title}\n\n${captionWithHashtags(t)}` : captionWithHashtags(t)} />}
              >
                {t.title ? <p className="text-sm font-medium text-foreground">{t.title}</p> : null}
                {t.caption ? <p className="text-xs leading-relaxed whitespace-pre-wrap text-foreground/90">{t.caption}</p> : null}
                {t.hashtags.length ? <p className="text-xs text-primary">{t.hashtags.map((h) => `#${h.replace(/^#+/, "")}`).join(" ")}</p> : null}
                {!t.title && !t.caption && !t.hashtags.length ? <p className="text-xs text-muted-foreground">Empty.</p> : null}
                {over ? <p className="text-[11px] text-destructive">Over the platform limits — edit to shorten.</p> : null}
              </Section>
            );
          })
        : null}
      {open ? <PublishTextsDialog clip={{ ...base, publish }} open={open} onOpenChange={setOpen} /> : null}
    </div>
  );
}
