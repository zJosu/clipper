"use client";

import { Upload } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";

import { cn } from "@/lib/utils";

const VIDEO_EXTENSIONS = [".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mpg", ".mpeg", ".ts", ".mts", ".wmv", ".flv"];
export const VIDEO_ACCEPT = ["video/*", ...VIDEO_EXTENSIONS].join(",");

export function isVideoFile(file: File): boolean {
  if (file.type.startsWith("video/")) return true;
  const name = file.name.toLowerCase();
  return VIDEO_EXTENSIONS.some((ext) => name.endsWith(ext));
}

export interface UploadDropzoneProps {
  onFile: (file: File) => void;
  /** Called with a message when the dropped file is not a video. */
  onReject: (message: string) => void;
  disabled?: boolean;
  className?: string;
}

/** Drag & drop area + file picker for a single local video. */
export function UploadDropzone({ onFile, onReject, disabled, className }: UploadDropzoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  const accept = (files: FileList | null) => {
    const file = files?.[0];
    if (!file) return;
    if (!isVideoFile(file)) {
      onReject(`“${file.name}” doesn't look like a video file.`);
      return;
    }
    onFile(file);
  };

  const onDrop = (e: DragEvent<HTMLButtonElement>) => {
    e.preventDefault();
    setDragging(false);
    if (disabled) return;
    accept(e.dataTransfer.files);
  };

  return (
    <>
      <button
        type="button"
        disabled={disabled}
        onClick={() => inputRef.current?.click()}
        onDragEnter={(e) => {
          e.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragOver={(e) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = disabled ? "none" : "copy";
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={onDrop}
        className={cn(
          "group flex w-full items-center gap-3 rounded-xl border border-dashed px-4 py-3.5 text-left transition-[background-color,border-color] duration-150 outline-none",
          "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
          dragging
            ? "border-primary bg-primary/8"
            : "border-border bg-surface-2/20 hover:border-foreground/20 hover:bg-surface-2/50",
          className,
        )}
      >
        <span
          className={cn(
            "flex size-9 shrink-0 items-center justify-center rounded-lg border bg-surface-2 transition-colors duration-150",
            dragging ? "border-primary/50 text-primary" : "border-border text-muted-foreground group-hover:text-foreground",
          )}
        >
          <Upload className="size-4" aria-hidden />
        </span>
        <span className="min-w-0">
          <span className="block text-sm font-medium">
            {dragging ? "Drop to upload" : "Drop a video file here or browse"}
          </span>
          <span className="block text-xs text-muted-foreground">MP4, MOV, MKV, WebM… streamed to your local backend</span>
        </span>
      </button>
      <input
        ref={inputRef}
        type="file"
        accept={VIDEO_ACCEPT}
        className="sr-only"
        tabIndex={-1}
        aria-hidden
        onChange={(e) => {
          accept(e.target.files);
          e.target.value = "";
        }}
      />
    </>
  );
}
