"use client";

import { FileText, Loader2, Scissors, Video } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { toast } from "sonner";

import { EmptyState, ErrorState, Kbd, Timestamp } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { isApiError, mediaUrl } from "@/lib/api/client";
import { LIMITS } from "@/lib/api/constants";
import { useCreateClip, useTranscript } from "@/lib/api/hooks";
import type { ProjectRead, Segment } from "@/lib/api/types";
import { formatDuration, formatTimestamp, parseTimestamp } from "@/lib/format";
import { useSoloPlayback } from "@/lib/solo-playback";
import { cn } from "@/lib/utils";

import { languageLabel } from "@/components/settings/languages";

import { editorHref } from "./clip-actions";

/** Minimum clip length accepted by the backend (api/projects.py MIN_CLIP_S). */
const MIN_CLIP_S = 1;

function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  return el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName);
}

/** Timestamp text input that commits a parsed value on blur / Enter. */
function TimeInput({
  value,
  onCommit,
  label,
}: {
  value: number | null;
  onCommit: (v: number | null) => void;
  label: string;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const commit = () => {
    if (draft === null) return;
    const text = draft.trim();
    setDraft(null);
    if (!text) {
      setInvalid(false);
      onCommit(null);
      return;
    }
    const parsed = parseTimestamp(text);
    setInvalid(parsed === null);
    if (parsed !== null) onCommit(parsed);
  };
  const onKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commit();
    } else if (e.key === "Escape") {
      setDraft(null);
      setInvalid(false);
    }
  };
  return (
    <Input
      value={draft ?? (value === null ? "" : formatTimestamp(value, { decimals: 1, forceDecimals: true }))}
      onChange={(e) => {
        setDraft(e.target.value);
        setInvalid(false);
      }}
      onBlur={commit}
      onKeyDown={onKeyDown}
      placeholder="mm:ss.s"
      aria-label={label}
      aria-invalid={invalid || undefined}
      className="w-28 font-mono text-xs tabular-nums"
    />
  );
}

function TranscriptPanel({
  projectId,
  time,
  onSeek,
  onSetIn,
  onSetOut,
}: {
  projectId: string;
  time: number;
  onSeek: (t: number) => void;
  onSetIn: (t: number) => void;
  onSetOut: (t: number) => void;
}) {
  const transcript = useTranscript(projectId);
  const [follow, setFollow] = useState(true);
  const listRef = useRef<HTMLOListElement>(null);
  const segments = useMemo(() => transcript.data?.segments ?? [], [transcript.data]);
  const activeIdx = useMemo(() => segments.findIndex((s) => time >= s.start && time < s.end), [segments, time]);

  useEffect(() => {
    if (!follow || activeIdx < 0) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-seg="${activeIdx}"]`);
    el?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [activeIdx, follow]);

  let body;
  if (transcript.isPending) {
    body = (
      <div className="space-y-3 p-4" aria-hidden>
        {Array.from({ length: 8 }, (_, i) => (
          <div key={i} className="space-y-1.5">
            <Skeleton className="h-3 w-16" />
            <Skeleton className="h-3.5 w-full" />
          </div>
        ))}
      </div>
    );
  } else if (transcript.isError) {
    body =
      isApiError(transcript.error) && transcript.error.isNotFound ? (
        <EmptyState
          icon={FileText}
          variant="plain"
          title="No transcript"
          description="This video has no speech or hasn't been transcribed. Use the player to pick in/out points."
        />
      ) : (
        <ErrorState error={transcript.error} onRetry={() => void transcript.refetch()} compact className="m-3" />
      );
  } else if (segments.length === 0) {
    body = (
      <EmptyState
        icon={FileText}
        variant="plain"
        title="No speech detected"
        description="Whisper found no dialogue in this video. Use the player to pick in/out points."
      />
    );
  } else {
    body = (
      <ol ref={listRef} className="space-y-0.5 p-2">
        {segments.map((seg: Segment, i) => {
          const active = i === activeIdx;
          return (
            <li key={seg.id} data-seg={i} className="group/seg relative">
              <button
                type="button"
                onClick={() => onSeek(seg.start)}
                className={cn(
                  "w-full rounded-lg px-2.5 py-2 text-left transition-colors duration-150 outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                  active ? "bg-primary/10" : "hover:bg-surface-2/70",
                )}
              >
                <Timestamp seconds={seg.start} decimals={0} className={cn("text-[11px]", active ? "text-primary" : "text-muted-foreground")} />
                <p className={cn("mt-0.5 pr-16 text-[13px] leading-relaxed", active ? "text-foreground" : "text-foreground/80")}>
                  {seg.text.trim()}
                </p>
              </button>
              <div className="absolute top-1.5 right-1.5 flex gap-1 opacity-0 transition-opacity duration-150 group-focus-within/seg:opacity-100 group-hover/seg:opacity-100">
                <Button variant="outline" size="xs" onClick={() => onSetIn(seg.start)} title="Set in point to this sentence">
                  In
                </Button>
                <Button variant="outline" size="xs" onClick={() => onSetOut(seg.end)} title="Set out point to the end of this sentence">
                  Out
                </Button>
              </div>
            </li>
          );
        })}
      </ol>
    );
  }

  return (
    <section className="flex max-h-[640px] min-h-80 flex-col overflow-hidden rounded-xl border border-border bg-card" aria-label="Transcript">
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <p className="text-sm font-medium">
          Transcript
          {transcript.data?.language ? (
            <span className="ml-1.5 text-xs font-normal text-muted-foreground">{languageLabel(transcript.data.language)}</span>
          ) : null}
        </p>
        {segments.length > 0 ? (
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            Follow
            <Switch size="sm" checked={follow} onCheckedChange={setFollow} aria-label="Follow playback" />
          </label>
        ) : null}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">{body}</div>
    </section>
  );
}

/** Source player with manual extraction (in/out points → POST /projects/{id}/clips) and transcript. */
export function SourceTab({ project }: { project: ProjectRead }) {
  const videoRef = useRef<HTMLVideoElement>(null);
  useSoloPlayback();
  const [time, setTime] = useState(0);
  const [inPoint, setInPoint] = useState<number | null>(null);
  const [outPoint, setOutPoint] = useState<number | null>(null);
  const [title, setTitle] = useState("");
  const create = useCreateClip({ silent: true });
  const router = useRouter();

  const src = mediaUrl(project.source_video_url);
  const duration = project.media_info?.duration ?? project.duration ?? 0;
  const aspect = project.media_info ? `${project.media_info.width} / ${project.media_info.height}` : "16 / 9";

  const current = () => videoRef.current?.currentTime ?? time;
  const seek = (t: number) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = Math.max(0, Math.min(t, duration || t));
    void v.play().catch(() => undefined);
  };
  /** Show the frame at a typed in / out point without starting playback. */
  const cue = (t: number | null) => {
    const v = videoRef.current;
    if (!v || t === null) return;
    v.currentTime = Math.max(0, Math.min(t, duration || t));
  };

  // I / O keyboard shortcuts (ignored while typing in a field)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      const t = videoRef.current?.currentTime;
      if (t === undefined) return;
      if (e.key === "i" || e.key === "I") {
        e.preventDefault();
        setInPoint(t);
      } else if (e.key === "o" || e.key === "O") {
        e.preventDefault();
        setOutPoint(t);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const length = inPoint !== null && outPoint !== null ? outPoint - inPoint : null;
  const validation =
    inPoint === null || outPoint === null
      ? null
      : outPoint <= inPoint
        ? "The out point must be after the in point."
        : outPoint - inPoint < MIN_CLIP_S
          ? `Clips must last at least ${MIN_CLIP_S} s.`
          : duration > 0 && outPoint > duration + 0.05
            ? "The out point is after the end of the video."
            : null;
  const canCreate = inPoint !== null && outPoint !== null && !validation && !create.isPending;

  const submit = () => {
    if (!canCreate || inPoint === null || outPoint === null) return;
    create.mutate(
      {
        projectId: project.id,
        body: {
          start: Math.round(inPoint * 1000) / 1000,
          end: Math.round(outPoint * 1000) / 1000,
          ...(title.trim() ? { title: title.trim() } : {}),
        },
      },
      {
        onSuccess: (clip) => {
          toast.success("Clip created", {
            description: "The preview is rendering in the background.",
            action: { label: "Open editor", onClick: () => router.push(editorHref(clip)) },
          });
          setInPoint(null);
          setOutPoint(null);
          setTitle("");
        },
      },
    );
  };

  if (!src) {
    return (
      <EmptyState
        icon={Video}
        title="Source video not available"
        description="The video hasn't been imported yet or its file was removed."
      />
    );
  }

  const pct = (t: number) => (duration > 0 ? `${Math.min(100, Math.max(0, (t / duration) * 100))}%` : "0%");

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">
      <div className="space-y-4">
        <div className="overflow-hidden rounded-xl border border-border bg-black">
          <video
            ref={videoRef}
            src={src}
            controls
            data-solo-playback=""
            preload="metadata"
            playsInline
            onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
            onSeeked={(e) => setTime(e.currentTarget.currentTime)}
            className="mx-auto max-h-[60vh] w-full"
            style={{ aspectRatio: aspect }}
          />
        </div>

        {/* range overview: click to seek. Pointer-only shortcut: keyboard and screen-reader users seek with the
            native video controls above (a keyboard "click" has no position and would always jump to 0:00). */}
        {duration > 0 ? (
          <div
            aria-hidden
            title="Click to seek"
            className="relative block h-6 w-full cursor-pointer rounded-md bg-muted/60"
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              seek(((e.clientX - r.left) / r.width) * duration);
            }}
          >
            {inPoint !== null && outPoint !== null && outPoint > inPoint ? (
              <span
                className="absolute inset-y-0 rounded-sm border-x-2 border-primary bg-primary/25"
                style={{ left: pct(inPoint), width: `calc(${pct(outPoint)} - ${pct(inPoint)})` }}
              />
            ) : null}
            {inPoint !== null ? <span className="absolute inset-y-0 w-0.5 bg-primary" style={{ left: pct(inPoint) }} /> : null}
            {outPoint !== null ? <span className="absolute inset-y-0 w-0.5 bg-primary" style={{ left: pct(outPoint) }} /> : null}
            <span className="absolute -inset-y-0.5 w-px bg-foreground" style={{ left: pct(time) }} />
          </div>
        ) : null}

        <section className="space-y-4 rounded-xl border border-border bg-card p-4" aria-labelledby="manual-title">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 id="manual-title" className="flex items-center gap-2 text-sm font-semibold">
              <Scissors className="size-4 text-primary" aria-hidden />
              Manual extraction
            </h3>
            <p className="text-xs text-muted-foreground">
              Press <Kbd>I</Kbd> / <Kbd>O</Kbd> to mark in / out at the playhead
            </p>
          </div>
          <div className="flex flex-wrap items-end gap-x-5 gap-y-3">
            <div className="space-y-1.5">
              <p className="text-xs text-muted-foreground">In</p>
              <div className="flex items-center gap-1.5">
                <TimeInput
                  value={inPoint}
                  onCommit={(t) => {
                    setInPoint(t);
                    cue(t);
                  }}
                  label="In point"
                />
                <Button variant="outline" size="sm" onClick={() => setInPoint(current())}>
                  Set in
                </Button>
              </div>
            </div>
            <div className="space-y-1.5">
              <p className="text-xs text-muted-foreground">Out</p>
              <div className="flex items-center gap-1.5">
                <TimeInput
                  value={outPoint}
                  onCommit={(t) => {
                    setOutPoint(t);
                    cue(t);
                  }}
                  label="Out point"
                />
                <Button variant="outline" size="sm" onClick={() => setOutPoint(current())}>
                  Set out
                </Button>
              </div>
            </div>
            <div className="space-y-1.5">
              <p className="text-xs text-muted-foreground">Length</p>
              <p className="flex h-8 items-center font-mono text-sm tabular-nums">
                {length !== null && length > 0 ? formatDuration(length) : "—"}
              </p>
            </div>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input
              value={title}
              onChange={(e) => setTitle(e.target.value.slice(0, LIMITS.clipTitleMaxLength))}
              placeholder="Clip title (optional)"
              aria-label="Clip title"
              className="flex-1"
              onKeyDown={(e) => {
                if (e.key === "Enter") submit();
              }}
            />
            <Button onClick={submit} disabled={!canCreate}>
              {create.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Scissors aria-hidden />}
              Create clip
            </Button>
          </div>
          {validation ? <p className="text-xs text-destructive">{validation}</p> : null}
          {create.isError ? <p className="text-xs text-destructive">{create.error.message}</p> : null}
          <p className="text-xs text-muted-foreground">
            Manual clips use the project&apos;s format and subtitle settings; fine-tune them in the editor afterwards.
          </p>
        </section>
      </div>

      <TranscriptPanel
        projectId={project.id}
        time={time}
        onSeek={seek}
        onSetIn={setInPoint}
        onSetOut={setOutPoint}
      />
    </div>
  );
}
