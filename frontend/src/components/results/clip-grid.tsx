"use client";

import type { AspectRatio, ClipRead } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { ClipCard } from "./clip-card";
import type { ClipSelection } from "./clip-selection";

const GRID_BY_ASPECT: Record<AspectRatio, string> = {
  "9:16": "grid-cols-2 md:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-5",
  "4:5": "grid-cols-2 md:grid-cols-3 lg:grid-cols-4",
  "1:1": "grid-cols-1 min-[420px]:grid-cols-2 md:grid-cols-3 lg:grid-cols-4",
  "16:9": "grid-cols-1 sm:grid-cols-2 xl:grid-cols-3",
};

export function ClipGrid({
  clips,
  selection,
  showProject,
  aspect = "9:16",
  dimmed,
}: {
  clips: ClipRead[];
  selection: ClipSelection;
  showProject?: boolean;
  /** Dominant aspect ratio, decides column density. */
  aspect?: AspectRatio;
  /** Data is being refetched with different params. */
  dimmed?: boolean;
}) {
  return (
    <div className={cn("grid gap-4 transition-opacity duration-150", GRID_BY_ASPECT[aspect], dimmed && "opacity-60")}>
      {clips.map((clip) => (
        <ClipCard
          key={clip.id}
          clip={clip}
          selected={selection.isSelected(clip.id)}
          onSelectedChange={(on) => selection.toggle(clip.id, on)}
          showProject={showProject}
          className="animate-fade-in-up"
        />
      ))}
    </div>
  );
}

/** Most common export aspect ratio among clips (falls back to `fallback`). */
export function dominantAspect(clips: ClipRead[], fallback: AspectRatio = "9:16"): AspectRatio {
  const counts = new Map<AspectRatio, number>();
  for (const c of clips) counts.set(c.export_settings.aspect_ratio, (counts.get(c.export_settings.aspect_ratio) ?? 0) + 1);
  let best = fallback;
  let max = 0;
  for (const [k, v] of counts) {
    if (v > max) {
      best = k;
      max = v;
    }
  }
  return best;
}
