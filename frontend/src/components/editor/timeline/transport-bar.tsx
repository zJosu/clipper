"use client";

import {
  Keyboard,
  Pause,
  Play,
  Repeat,
  SkipBack,
  SkipForward,
  StepBack,
  StepForward,
  Volume2,
  VolumeX,
} from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Toggle } from "@/components/ui/toggle";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatTimestamp } from "@/lib/format";

import { useEditor } from "../editor-context";
import { usePlayerSelector, usePlaying } from "../player-controller";

function IconButton({
  label,
  shortcut,
  onClick,
  children,
  className,
}: {
  label: string;
  shortcut?: string;
  onClick: () => void;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="icon-sm" onClick={onClick} aria-label={label} className={className}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>
        {label}
        {shortcut ? <span className="ml-1.5 text-muted-foreground">{shortcut}</span> : null}
      </TooltipContent>
    </Tooltip>
  );
}

/** Playback controls, current time and timeline tools. */
export function TransportBar({
  zoomControls,
  editTools,
  onOpenShortcuts,
}: {
  zoomControls: ReactNode;
  editTools?: ReactNode;
  onOpenShortcuts: () => void;
}) {
  const { controller, source } = useEditor();
  const playing = usePlaying(controller);
  const loop = usePlayerSelector(controller, (c) => c.loop);
  const muted = usePlayerSelector(controller, (c) => c.muted);
  const rateLabel = usePlayerSelector(controller, (c) =>
    c.reverse ? `◀ ${c.reverse}×` : c.playing && c.rate !== 1 ? `${c.rate}×` : "",
  );

  return (
    <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-2 gap-y-1 border-b border-border px-2 py-1 sm:px-3">
      <div className="flex min-w-0 items-center gap-0.5">
        <IconButton label="Go to clip start" shortcut="Home" onClick={() => { controller.pause(); controller.seek(0); }}>
          <SkipBack aria-hidden />
        </IconButton>
        <IconButton label="Previous frame" shortcut="," onClick={() => controller.step(-1)} className="hidden sm:inline-flex">
          <StepBack aria-hidden />
        </IconButton>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              size="icon"
              onClick={() => controller.toggle()}
              aria-label={playing ? "Pause" : "Play"}
              className="mx-0.5 rounded-full"
            >
              {playing ? <Pause className="fill-current" aria-hidden /> : <Play className="translate-x-px fill-current" aria-hidden />}
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            {playing ? "Pause" : "Play"} <span className="ml-1.5 text-muted-foreground">Space</span>
          </TooltipContent>
        </Tooltip>
        <IconButton label="Next frame" shortcut="." onClick={() => controller.step(1)} className="hidden sm:inline-flex">
          <StepForward aria-hidden />
        </IconButton>
        <IconButton label="Go to clip end" shortcut="End" onClick={() => { controller.pause(); controller.seek(controller.duration); }}>
          <SkipForward aria-hidden />
        </IconButton>
        <Tooltip>
          <TooltipTrigger asChild>
            <Toggle
              size="sm"
              pressed={loop}
              onPressedChange={(v) => controller.setLoop(v)}
              aria-label="Loop playback"
              className="ml-1 size-7 min-w-7 px-0 data-[state=on]:text-primary"
            >
              <Repeat aria-hidden />
            </Toggle>
          </TooltipTrigger>
          <TooltipContent>Loop the clip</TooltipContent>
        </Tooltip>
        {source.hasAudio ? (
          <IconButton label={muted ? "Unmute" : "Mute"} shortcut="M" onClick={() => controller.toggleMute()}>
            {muted ? <VolumeX aria-hidden className="text-warning" /> : <Volume2 aria-hidden />}
          </IconButton>
        ) : null}
        <TimeDisplay />
        {rateLabel ? (
          <span className="ml-1 rounded bg-primary/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-primary">{rateLabel}</span>
        ) : null}
      </div>
      {editTools}
      <div className="flex items-center gap-1">
        {zoomControls}
        <IconButton label="Keyboard shortcuts" shortcut="?" onClick={onOpenShortcuts} className="hidden sm:inline-flex">
          <Keyboard aria-hidden />
        </IconButton>
      </div>
    </div>
  );
}

function TimeDisplay() {
  const { controller } = useEditor();
  // centiseconds → at most ~100 renders/s of this tiny component while playing
  const cs = usePlayerSelector(controller, (c) => Math.floor(c.time * 100));
  const totalCs = usePlayerSelector(controller, (c) => Math.round(c.duration * 100));
  const srcDs = usePlayerSelector(controller, (c) => Math.floor(c.sourceTime() * 10));
  return (
    <div className="ml-1.5 flex shrink-0 items-baseline gap-2 font-mono text-xs tabular-nums sm:ml-2" data-testid="time-display">
      <span className="text-foreground" title="Clip (output) time">
        {formatTimestamp(cs / 100, { decimals: 2, forceDecimals: true })}
      </span>
      <span className="hidden text-muted-foreground min-[480px]:inline">
        / {formatTimestamp(totalCs / 100, { decimals: 2, forceDecimals: true })}
      </span>
      <span className="hidden text-[10px] text-muted-foreground md:inline" title="Source time of the frame shown">
        src {formatTimestamp(srcDs / 10, { decimals: 1 })}
      </span>
    </div>
  );
}
