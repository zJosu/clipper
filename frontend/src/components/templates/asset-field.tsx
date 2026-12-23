"use client";

import { AlertTriangle, Film, ImageIcon, Loader2, Trash2, Upload, X } from "lucide-react";
import { useRef } from "react";

import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { mediaUrl } from "@/lib/api/client";
import { useAssets, useDeleteAsset, useUploadAsset } from "@/lib/api/hooks";
import type { AssetRead } from "@/lib/api/types";
import { formatBytes, formatDuration } from "@/lib/format";
import { cn } from "@/lib/utils";

const IMAGE_ACCEPT = ".png,.jpg,.jpeg,.webp,.svg,image/png,image/jpeg,image/webp,image/svg+xml";
export const VIDEO_ACCEPT = ".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm";

export function AssetThumb({ asset, className }: { asset: AssetRead | undefined; className?: string }) {
  if (!asset) {
    return (
      <span className={cn("flex items-center justify-center rounded-md border border-border bg-surface-2", className)}>
        <ImageIcon className="size-4 text-muted-foreground" aria-hidden />
      </span>
    );
  }
  return asset.kind === "image" ? (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={mediaUrl(asset.url)}
      alt=""
      className={cn("rounded-md border border-border bg-[repeating-conic-gradient(#3f3f46_0%_25%,#27272a_0%_50%)] bg-[length:12px_12px] object-contain", className)}
    />
  ) : (
    <video
      src={mediaUrl(asset.url)}
      muted
      playsInline
      preload="metadata"
      className={cn("rounded-md border border-border bg-black object-cover", className)}
    />
  );
}

/**
 * Pick an uploaded asset or upload a new one (PUT /api/assets with real byte progress).
 * `kinds` restricts the selectable/uploadable types.
 */
export function AssetField({
  label,
  value,
  onChange,
  kinds,
  disabled,
}: {
  label: string;
  value: string | null;
  onChange: (assetId: string | null, asset: AssetRead | null) => void;
  kinds: readonly ("image" | "video")[];
  disabled?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const assets = useAssets();
  const upload = useUploadAsset();
  const del = useDeleteAsset({ silent: true });
  const options = (assets.data ?? []).filter((a) => kinds.includes(a.kind));
  const selected = (assets.data ?? []).find((a) => a.id === value);
  const accept = [kinds.includes("image") ? IMAGE_ACCEPT : "", kinds.includes("video") ? VIDEO_ACCEPT : ""]
    .filter(Boolean)
    .join(",");
  const st = upload.state;

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    const asset = await upload.start(file);
    if (asset) onChange(asset.id, asset);
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-3">
        <AssetThumb asset={selected} className="size-14 shrink-0" />
        <div className="min-w-0 flex-1 space-y-1">
          {options.length ? (
            <Select
              value={value ?? ""}
              onValueChange={(id) => onChange(id, options.find((a) => a.id === id) ?? null)}
              disabled={disabled}
            >
              <SelectTrigger className="w-full" aria-label={`${label}: choose an uploaded file`}>
                <SelectValue placeholder="Choose an uploaded file" />
              </SelectTrigger>
              <SelectContent>
                {options.map((a) => (
                  <SelectItem key={a.id} value={a.id}>
                    {a.kind === "video" ? <Film aria-hidden /> : <ImageIcon aria-hidden />}
                    <span className="truncate">{a.filename}</span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <p className="text-xs text-muted-foreground">No {kinds.join(" or ")} uploaded yet.</p>
          )}
          {selected ? (
            <p className="truncate text-[11px] text-muted-foreground tabular-nums">
              {selected.kind === "video" ? "Video" : "Image"}
              {selected.width && selected.height ? ` · ${selected.width}×${selected.height}` : ""}
              {selected.duration ? ` · ${formatDuration(selected.duration)}` : ""}
            </p>
          ) : value ? (
            <p className="text-[11px] text-warning">The selected file is no longer available.</p>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => inputRef.current?.click()}
            disabled={disabled || st.status === "uploading"}
          >
            <Upload aria-hidden />
            Upload
          </Button>
          {value ? (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              onClick={() => onChange(null, null)}
              disabled={disabled}
              aria-label={`Remove ${label.toLowerCase()}`}
            >
              <X aria-hidden />
            </Button>
          ) : null}
        </div>
        <input
          ref={inputRef}
          type="file"
          accept={accept}
          className="hidden"
          onChange={(e) => {
            void onFile(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </div>

      {st.status === "uploading" ? (
        <div className="space-y-1 rounded-lg border border-border bg-surface-2/30 px-3 py-2">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground tabular-nums">
            <span className="flex min-w-0 items-center gap-1.5">
              <Loader2 className="size-3 shrink-0 animate-spin" aria-hidden />
              <span className="truncate">
                {st.progress.fraction >= 1 ? "Checking the file…" : `Uploading ${st.file.name}`}
              </span>
            </span>
            <span className="shrink-0">
              {formatBytes(st.progress.loaded)} / {formatBytes(st.progress.total)}
            </span>
          </div>
          <Progress value={st.progress.fraction * 100} className="h-1" aria-label={`${label} upload progress`} />
          <div className="flex justify-end">
            <Button type="button" variant="ghost" size="xs" onClick={upload.cancel}>
              Cancel
            </Button>
          </div>
        </div>
      ) : st.status === "error" ? (
        <p className="flex items-start gap-1.5 text-[11px] text-destructive" role="alert">
          <AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden />
          {st.error.message}
        </p>
      ) : null}

      {selected && !disabled ? (
        <button
          type="button"
          onClick={() =>
            del.mutate(selected.id, {
              onSuccess: () => onChange(null, null),
            })
          }
          disabled={del.isPending}
          className="inline-flex items-center gap-1 text-[11px] text-muted-foreground underline-offset-4 hover:text-destructive hover:underline disabled:opacity-50"
        >
          <Trash2 className="size-3" aria-hidden />
          Delete this file from the library
        </button>
      ) : null}
      {del.isError ? <p className="text-[11px] text-destructive">{del.error.message}</p> : null}
    </div>
  );
}
