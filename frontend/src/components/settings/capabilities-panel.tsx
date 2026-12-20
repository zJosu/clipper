"use client";

import {
  AlertTriangle,
  BrainCircuit,
  Check,
  Clapperboard,
  Cloud,
  Cpu,
  Eye,
  HardDrive,
  Mic,
  RefreshCw,
  ScanFace,
  Type,
  X,
} from "lucide-react";
import type { ReactNode } from "react";

import { ErrorState } from "@/components/common";
import { CommandSnippet } from "@/components/processing/copy-button";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useCapabilities } from "@/lib/api/hooks";
import type { Capabilities, ModelStatus } from "@/lib/api/types";
import { cn } from "@/lib/utils";

type Level = "ok" | "warn" | "error" | "off";

function Dot({ level }: { level: Level }) {
  const Icon = level === "ok" ? Check : level === "off" ? null : level === "warn" ? AlertTriangle : X;
  return (
    <span
      className={cn(
        "flex size-5 shrink-0 items-center justify-center rounded-full",
        level === "ok" && "bg-success/15 text-success",
        level === "warn" && "bg-warning/15 text-warning",
        level === "error" && "bg-destructive/15 text-destructive",
        level === "off" && "bg-muted text-muted-foreground",
      )}
      aria-label={level === "ok" ? "OK" : level === "warn" ? "Warning" : level === "error" ? "Missing" : "Disabled"}
    >
      {Icon ? <Icon className="size-3" aria-hidden /> : <span className="size-1.5 rounded-full bg-current" />}
    </span>
  );
}

/** Extract an install command from backend details like "Run: ollama pull qwen3.5:9b". */
function commandFrom(detail: string): string | null {
  const m = /^Run:\s*(.+)$/i.exec(detail.trim());
  return m ? m[1].trim() : null;
}

function StatusCard({
  icon: Icon,
  title,
  level,
  summary,
  children,
}: {
  icon: typeof Cpu;
  title: string;
  level: Level;
  summary: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4">
      <div className="flex items-start gap-3">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-2 text-muted-foreground">
          <Icon className="size-4" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm font-medium">{title}</p>
            <Dot level={level} />
          </div>
          <div className="mt-0.5 text-xs [overflow-wrap:anywhere] text-muted-foreground">{summary}</div>
        </div>
      </div>
      {children ? <div className="space-y-2">{children}</div> : null}
    </div>
  );
}

function Feature({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px]",
        ok ? "border-success/25 text-success" : "border-border text-muted-foreground line-through decoration-muted-foreground/50",
      )}
    >
      {ok ? <Check className="size-3" aria-hidden /> : <X className="size-3" aria-hidden />}
      {label}
    </span>
  );
}

function ModelCard({
  icon,
  title,
  model,
  ollamaReachable,
  usesOllama,
  disabledText,
}: {
  icon: typeof Cpu;
  title: string;
  model: ModelStatus | null;
  ollamaReachable: boolean;
  usesOllama: boolean;
  disabledText?: string;
}) {
  if (!model) {
    return <StatusCard icon={icon} title={title} level="off" summary={disabledText ?? "Disabled"} />;
  }
  const cmd = commandFrom(model.detail);
  const unreachable = usesOllama && !ollamaReachable;
  return (
    <StatusCard
      icon={icon}
      title={title}
      level={model.installed ? "ok" : unreachable ? "error" : "warn"}
      summary={
        <>
          <span className="font-mono text-foreground/90">{model.name}</span>
          {" · "}
          {model.installed ? (usesOllama ? "Installed" : "Available") : unreachable ? "Ollama not reachable" : model.detail && !cmd ? model.detail : "Not installed"}
        </>
      }
    >
      {!model.installed && unreachable ? (
        <>
          <p className="text-xs text-muted-foreground">Start Ollama, then refresh:</p>
          <CommandSnippet command="ollama serve" />
        </>
      ) : !model.installed && cmd ? (
        <CommandSnippet command={cmd} />
      ) : null}
    </StatusCard>
  );
}

function CapabilitiesGrid({ caps }: { caps: Capabilities }) {
  const encoder = caps.has_videotoolbox ? "VideoToolbox (hardware)" : caps.has_libx264 ? "libx264 (software)" : "No H.264 encoder";
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      <StatusCard
        icon={Clapperboard}
        title="FFmpeg"
        level={!caps.ffmpeg_ok ? "error" : caps.has_libass && caps.has_videotoolbox ? "ok" : "warn"}
        summary={
          caps.ffmpeg_ok ? (
            <>
              {caps.ffmpeg_version ?? "Unknown version"} · {encoder}
            </>
          ) : (
            "Not usable — nothing can be imported or rendered"
          )
        }
      >
        <div className="flex flex-wrap gap-1.5">
          <Feature ok={caps.has_libass} label="libass" />
          <Feature ok={caps.has_videotoolbox} label="VideoToolbox" />
          <Feature ok={caps.has_libx264} label="libx264" />
        </div>
        <p className="truncate font-mono text-[11px] text-muted-foreground" title={caps.ffmpeg_path}>
          {caps.ffmpeg_path}
        </p>
        {!caps.has_libass ? <CommandSnippet command="brew install ffmpeg-full" /> : null}
      </StatusCard>

      {caps.llm_provider === "openai" ? (
        <StatusCard
          icon={Cloud}
          title="OpenAI API"
          level={caps.openai_configured && caps.openai_models.length > 0 ? "ok" : "error"}
          summary={
            !caps.openai_configured
              ? "No API key — add OPENAI_API_KEY to the .env file and restart"
              : caps.openai_models.length > 0
                ? `Connected · ${caps.openai_models.length} models available to your key`
                : "The key could not list models (see the warning above)"
          }
        >
          <p className="text-[11px] text-muted-foreground">
            Transcripts and small keyframes are sent to OpenAI. Audio, video and Whisper stay on this Mac.
          </p>
        </StatusCard>
      ) : null}

      <StatusCard
        icon={Cpu}
        title="Ollama"
        level={caps.ollama_reachable ? "ok" : caps.llm_provider === "openai" ? "off" : "error"}
        summary={
          caps.ollama_reachable
            ? `${caps.ollama_models.length} model${caps.ollama_models.length === 1 ? "" : "s"} installed`
            : caps.llm_provider === "openai"
              ? "Not running — not needed while the OpenAI provider is selected"
              : "Not reachable — AI analysis falls back to audio/visual signals"
        }
      >
        {caps.ollama_reachable ? (
          caps.ollama_models.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {caps.ollama_models.map((m) => (
                <span key={m} className="rounded-md border border-border bg-surface-2/50 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                  {m}
                </span>
              ))}
            </div>
          ) : null
        ) : caps.llm_provider === "openai" ? null : (
          <CommandSnippet command="ollama serve" />
        )}
      </StatusCard>

      <ModelCard
        icon={BrainCircuit}
        title="Language model"
        model={caps.llm}
        ollamaReachable={caps.ollama_reachable}
        usesOllama={caps.llm_provider !== "openai"}
      />
      <ModelCard
        icon={Eye}
        title="Vision model"
        model={caps.vision}
        ollamaReachable={caps.ollama_reachable}
        usesOllama={caps.llm_provider !== "openai"}
        disabledText="Disabled — keyframe captions are not used"
      />
      <ModelCard icon={Mic} title="Whisper" model={caps.whisper} ollamaReachable usesOllama={false} />
      <ModelCard icon={ScanFace} title="Face detector" model={caps.face_detector} ollamaReachable usesOllama={false} />

      <StatusCard
        icon={HardDrive}
        title="Disk"
        level={caps.warnings.some((w) => w.toLowerCase().includes("disk")) ? "warn" : "ok"}
        summary={<span className="tabular-nums">{caps.disk_free_gb.toFixed(1)} GB free</span>}
      >
        <p className="truncate font-mono text-[11px] text-muted-foreground" title={caps.data_dir}>
          {caps.data_dir}
        </p>
      </StatusCard>

      <StatusCard
        icon={Type}
        title="Subtitle fonts"
        level={caps.fonts.length > 0 ? "ok" : "warn"}
        summary={caps.fonts.length > 0 ? `${caps.fonts.length} font famil${caps.fonts.length === 1 ? "y" : "ies"}` : "No fonts found"}
      >
        {caps.fonts.length > 0 ? (
          <p className="text-[11px] leading-relaxed text-muted-foreground">{caps.fonts.join(", ")}</p>
        ) : null}
      </StatusCard>
    </div>
  );
}

/** GET /api/system/capabilities rendered as status cards with install commands when something is missing. */
export function CapabilitiesPanel() {
  const caps = useCapabilities();
  return (
    <section aria-labelledby="system-title" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 id="system-title" className="text-base font-semibold tracking-tight">
            System status
          </h2>
          <p className="text-sm text-muted-foreground">Tools and AI models Clipper uses.</p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void caps.refetch()} disabled={caps.isFetching}>
          <RefreshCw className={cn(caps.isFetching && "animate-spin")} aria-hidden />
          Refresh
        </Button>
      </div>

      {caps.isPending ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-label="Loading" role="status">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-28 rounded-xl" />
          ))}
        </div>
      ) : caps.isError ? (
        <ErrorState error={caps.error} onRetry={() => void caps.refetch()} retrying={caps.isFetching} />
      ) : (
        <>
          {caps.data.warnings.length > 0 ? (
            <ul className="space-y-1.5">
              {caps.data.warnings.map((w) => (
                <li
                  key={w}
                  className="flex items-start gap-2 rounded-lg border border-warning/25 bg-warning/[0.06] px-3 py-2 text-xs text-muted-foreground"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
                  {w}
                </li>
              ))}
            </ul>
          ) : null}
          <CapabilitiesGrid caps={caps.data} />
        </>
      )}
    </section>
  );
}
