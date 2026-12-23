"use client";

import { Captions, Crop, Download, FileText, Palette, Send, Sparkles, Type, Volume2, ZoomIn } from "lucide-react";
import type { ComponentType } from "react";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

import { useEditor, type InspectorTab } from "../editor-context";
import { AudioTab } from "./audio-tab";
import { ClipTab } from "./clip-tab";
import { ExportTab } from "./export-tab";
import { FramingTab } from "./framing-tab";
import { MotionTab } from "./motion-tab";
import { PublishTab } from "./publish-tab";
import { StyleTab } from "./style-tab";
import { SubtitlesTab } from "./subtitles-tab";
import { TextTab } from "./text-tab";
import { ZoomTab } from "./zoom-tab";

const TABS: Array<{ id: InspectorTab; label: string; icon: ComponentType<{ className?: string }> }> = [
  { id: "clip", label: "Clip", icon: FileText },
  { id: "framing", label: "Framing", icon: Crop },
  { id: "subtitles", label: "Subtitles", icon: Captions },
  { id: "text", label: "Text", icon: Type },
  { id: "zoom", label: "Zoom", icon: ZoomIn },
  { id: "motion", label: "Viral", icon: Sparkles },
  { id: "style", label: "Style", icon: Palette },
  { id: "audio", label: "Audio", icon: Volume2 },
  { id: "publish", label: "Publish", icon: Send },
  { id: "export", label: "Export", icon: Download },
];

/** Right column: settings of the clip, one tab per concern. */
export function Inspector() {
  const { ui } = useEditor();
  return (
    <aside aria-label="Clip settings" className="flex min-h-0 min-w-0 flex-col bg-surface">
      <Tabs value={ui.tab} onValueChange={(v) => ui.setTab(v as InspectorTab)} className="flex min-h-0 flex-1 flex-col gap-0">
        <div className="shrink-0 overflow-x-auto border-b border-border px-1.5">
          <TabsList variant="line" className="h-11 w-full min-w-max justify-between gap-0">
            {TABS.map(({ id, label, icon: Icon }) => (
              <TabsTrigger key={id} value={id} className="h-9 flex-none gap-1.5 px-2 text-xs">
                <Icon className="size-3.5" aria-hidden />
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
          <TabsContent value="clip" className="animate-fade-in">
            <ClipTab />
          </TabsContent>
          <TabsContent value="framing" className="animate-fade-in">
            <FramingTab />
          </TabsContent>
          <TabsContent value="subtitles" className="animate-fade-in">
            <SubtitlesTab />
          </TabsContent>
          <TabsContent value="text" className="animate-fade-in">
            <TextTab />
          </TabsContent>
          <TabsContent value="zoom" className="animate-fade-in">
            <ZoomTab />
          </TabsContent>
          <TabsContent value="motion" className="animate-fade-in">
            <MotionTab />
          </TabsContent>
          <TabsContent value="style" className="animate-fade-in">
            <StyleTab />
          </TabsContent>
          <TabsContent value="audio" className="animate-fade-in">
            <AudioTab />
          </TabsContent>
          <TabsContent value="publish" className="animate-fade-in">
            <PublishTab />
          </TabsContent>
          <TabsContent value="export" className="animate-fade-in">
            <ExportTab />
          </TabsContent>
        </div>
      </Tabs>
    </aside>
  );
}
