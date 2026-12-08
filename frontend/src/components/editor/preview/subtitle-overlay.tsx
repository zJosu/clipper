"use client";

import { Fragment, memo, useMemo } from "react";

import type { FontInfo, SubtitleStyle, SubtitleTrack } from "@/lib/api/types";
import {
  activeCue,
  activeWordIndex,
  cueRenderWords,
  resolveFontFace,
  subtitleCss,
  subtitleMetrics,
} from "@/lib/subtitle-render";

import { usePlayerSelector, type PlayerController } from "../player-controller";

export interface SubtitleOverlayProps {
  controller: PlayerController;
  style: SubtitleStyle;
  track: SubtitleTrack | null;
  clipStart: number;
  /** export frame size (fixes font-size rounding and safe-zone clamping like the ASS) */
  outW: number;
  outH: number;
  frameW: number;
  frameH: number;
  fonts: FontInfo[];
  /** fixed clip time instead of the playhead (style thumbnails) */
  fixedTime?: number;
}

/** Live subtitle overlay: active cue + active word, styled with the backend's ASS mapping. */
export const SubtitleOverlay = memo(function SubtitleOverlay(props: SubtitleOverlayProps) {
  const { controller, track, clipStart, fixedTime } = props;
  // re-render only when the visible cue or highlighted word changes
  const key = usePlayerSelector(controller, (c) => {
    const t = fixedTime ?? c.time - clipStart;
    const cue = activeCue(track, t);
    return cue ? `${cue.id}:${activeWordIndex(cue, t)}:${cue.text}` : "";
  });
  return <StaticSubtitle {...props} cueKey={key} />;
});

function StaticSubtitle({
  controller,
  style,
  track,
  clipStart,
  outW,
  outH,
  frameW,
  frameH,
  fonts,
  fixedTime,
  cueKey,
}: SubtitleOverlayProps & { cueKey: string }) {
  const metrics = useMemo(() => subtitleMetrics(style, track, outW, outH, frameW, frameH), [style, track, outW, outH, frameW, frameH]);
  const resolved = useMemo(() => resolveFontFace(style.font_family, style.font_weight, fonts), [style.font_family, style.font_weight, fonts]);
  const css = useMemo(() => subtitleCss(style, metrics, resolved.weight), [style, metrics, resolved.weight]);
  if (!cueKey) return null;
  const t = fixedTime ?? controller.time - clipStart;
  const cue = activeCue(track, t);
  if (!cue) return null;
  const words = cueRenderWords(cue, style, t);
  return (
    <div style={css.container} aria-hidden data-subtitle-overlay="">
      <span style={css.text}>
        {words.map((w, i) => (
          <Fragment key={i}>
            {i > 0 ? " " : null}
            <span style={w.active ? css.activeWord : undefined}>{w.text}</span>
          </Fragment>
        ))}
      </span>
    </div>
  );
}
