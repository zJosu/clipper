"use client";

import { useState } from "react";

import { mediaUrl } from "@/lib/api/client";
import { useLibraryClips, useProject, useProjects } from "@/lib/api/hooks";
import { formatDuration } from "@/lib/format";

function FilmFrame({ src, duration, portrait = false }: { src?: string | null; duration?: number | null; portrait?: boolean }) {
  const [failed, setFailed] = useState<string>();
  const url = mediaUrl(src);
  const loaded = !!url && url !== failed;
  return (
    <span aria-hidden className={`film-frame ${portrait ? "film-frame-short" : "film-frame-long"}`}>
      {loaded ? (
        // Local project media comes from the user's FastAPI server.
        // eslint-disable-next-line @next/next/no-img-element
        <img src={url} alt="" onError={() => setFailed(url)} />
      ) : <span className="frame-guide"><i /><i /></span>}
      {loaded && duration ? <span className="film-duration">{formatDuration(duration)}</span> : null}
    </span>
  );
}

export function Hero() {
  const projects = useProjects({ limit: 8 });
  const clips = useLibraryClips({ limit: 12 }, { enabled: !!projects.data?.length });
  const clip = clips.data?.items.find(c => c.thumbnail_url && c.export_settings.aspect_ratio === "9:16");
  const original = useProject(clip?.project_id).data;
  const source = original?.thumbnail_url ? original : projects.data?.find(p => p.thumbnail_url);
  const duration = original && original.id === source?.id ? original.metadata?.duration ?? source.duration : source?.duration;
  return (
    <header className="text-center">
      <h1 className="hero-title">
        <span>Long videos <FilmFrame src={source?.thumbnail_url} duration={duration} /></span>{" "}
        <span><FilmFrame portrait src={clip?.thumbnail_url} /> into <em>shorts.</em></span>
      </h1>
      <p className="mx-auto mt-5 max-w-lg text-balance text-base leading-relaxed text-muted-foreground sm:text-lg">
        Find the highlights. Edit the framing and captions.
      </p>
    </header>
  );
}
