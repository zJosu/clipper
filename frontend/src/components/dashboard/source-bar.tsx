"use client";

import { ArrowRight, Loader2, Upload } from "lucide-react";
import { useRef, useState, type ClipboardEventHandler, type RefObject } from "react";

import { Button } from "@/components/ui/button";

const extensions = [".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mpg", ".mpeg", ".ts", ".mts", ".wmv", ".flv"];
const hint = "Paste a YouTube link or drop a video";

interface Props {
  url: string;
  inputRef: RefObject<HTMLInputElement | null>;
  busy: boolean;
  invalid: boolean;
  onChange: (value: string) => void;
  onPaste: ClipboardEventHandler<HTMLInputElement>;
  onSubmit: () => void;
  onFile: (file: File) => void;
  onReject: (message: string) => void;
}

export function SourceBar({ url, inputRef, busy, invalid, onChange, onPaste, onSubmit, onFile, onReject }: Props) {
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  const accept = (file?: File) => {
    if (!file) return;
    if (file.type.startsWith("video/") || extensions.some(ext => file.name.toLowerCase().endsWith(ext))) {
      onFile(file);
    } else {
      onReject(`“${file.name}” doesn't look like a video file.`);
    }
  };

  return (
    <form
      noValidate
      className="source-bar"
      data-dragging={dragging || undefined}
      onSubmit={event => {
        event.preventDefault();
        onSubmit();
      }}
      onDragOver={event => {
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={event => {
        event.preventDefault();
        setDragging(false);
        accept(event.dataTransfer.files[0]);
      }}
    >
      <Button
        type="button" variant="ghost" size="icon" className="size-10 shrink-0"
        aria-label="Browse for a video file" title="Browse for a video file"
        onClick={() => picker.current?.click()}
      >
        <Upload />
      </Button>
      <input
        type="file" ref={picker} accept={["video/*", ...extensions].join(",")} hidden
        onChange={event => {
          accept(event.target.files?.[0]);
          event.target.value = "";
        }}
      />
      <div className="relative min-w-0 flex-1">
        <input
          ref={inputRef} type="text" inputMode="url" aria-label="Video URL" aria-invalid={invalid || undefined}
          autoComplete="off" spellCheck={false} value={url} onChange={event => onChange(event.target.value)} onPaste={onPaste}
          placeholder={hint} className="h-12 w-full min-w-0 bg-transparent text-base placeholder:text-transparent focus:outline-none"
        />
        {!url && (
          <span aria-hidden className="pointer-events-none absolute inset-0 flex items-center pr-1 text-[13px] leading-tight text-muted-foreground sm:text-base">
            {dragging ? "Drop your video here" : hint}
          </span>
        )}
      </div>
      <Button type="submit" disabled={!url.trim() || busy} className="h-11 gap-2 rounded-xl px-4 disabled:opacity-100 sm:px-5">
        {busy ? "Fetching…" : "Generate"} {busy ? <Loader2 className="animate-spin" /> : <ArrowRight />}
      </Button>
    </form>
  );
}
