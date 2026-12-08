"use client";

import { AlertTriangle, Ban, CheckCircle2, ListPlus, Loader2, RotateCw, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type ClipboardEvent } from "react";

import { Thumbnail } from "@/components/project/thumbnail";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { api, ApiError } from "@/lib/api/client";
import type { ProbeResponse } from "@/lib/api/types";
import { formatDuration } from "@/lib/format";
import { cn } from "@/lib/utils";

import { LicenseBadge } from "./source-card";
import { describeSourceError } from "./source-errors";
import { MAX_BATCH_URLS, nextToProbe, parseUrlList } from "./url-list";

export type BatchItem =
  | { url: string; status: "pending" | "probing" }
  | { url: string; status: "ok"; data: ProbeResponse }
  | { url: string; status: "error"; error: ApiError };

/** A probed item that can be imported. */
export function isImportable(item: BatchItem): item is Extract<BatchItem, { status: "ok" }> {
  return item.status === "ok" && item.data.rights.download_permitted;
}

/**
 * List of URLs probed with POST /api/sources/probe (3 at a time). Controlled: the parent owns `items`
 * (so it can build the batch request), this hook runs the probes.
 */
export function useBatchProbes() {
  const [items, setItems] = useState<BatchItem[]>([]);
  const itemsRef = useRef<BatchItem[]>([]);
  const controllers = useRef(new Map<string, AbortController>());
  const pumpRef = useRef<() => void>(() => undefined);

  useEffect(() => {
    const map = controllers.current;
    return () => {
      for (const c of map.values()) c.abort();
      map.clear();
    };
  }, []);

  const update = useCallback((fn: (prev: BatchItem[]) => BatchItem[]) => {
    itemsRef.current = fn(itemsRef.current);
    setItems(itemsRef.current);
  }, []);

  /** Start probes for pending items while fewer than PROBE_CONCURRENCY are running. */
  const pump = useCallback(() => {
    const current = itemsRef.current;
    const urls = nextToProbe(current.map((i) => i.status)).map((i) => current[i].url);
    if (urls.length === 0) return;
    update((prev) => prev.map((it) => (urls.includes(it.url) && it.status === "pending" ? { url: it.url, status: "probing" } : it)));
    for (const url of urls) {
      const controller = new AbortController();
      controllers.current.set(url, controller);
      const settle = (next: BatchItem) => {
        if (controllers.current.get(url) !== controller) return; // removed or restarted meanwhile
        controllers.current.delete(url);
        update((prev) => prev.map((it) => (it.url === url ? next : it)));
        pumpRef.current();
      };
      api.sources
        .probe(url, controller.signal)
        .then((data) => settle({ url, status: "ok", data }))
        .catch((err: unknown) => {
          if (err instanceof ApiError && err.isCancelled) return;
          const error =
            err instanceof ApiError
              ? err
              : new ApiError({ code: "internal_error", message: String(err), recoverable: false, details: {} }, 0);
          settle({ url, status: "error", error });
        });
    }
  }, [update]);

  useEffect(() => {
    pumpRef.current = pump;
  }, [pump]);

  const add = useCallback(
    (urls: string[]) => {
      update((prev) => [...prev, ...urls.map((url): BatchItem => ({ url, status: "pending" }))].slice(0, MAX_BATCH_URLS));
      pump();
    },
    [update, pump],
  );

  const remove = useCallback(
    (url: string) => {
      controllers.current.get(url)?.abort();
      controllers.current.delete(url);
      update((prev) => prev.filter((it) => it.url !== url));
      pump();
    },
    [update, pump],
  );

  const retry = useCallback(
    (url: string) => {
      update((prev) => prev.map((it) => (it.url === url ? { url, status: "pending" } : it)));
      pump();
    },
    [update, pump],
  );

  const clear = useCallback(() => {
    for (const c of controllers.current.values()) c.abort();
    controllers.current.clear();
    update(() => []);
  }, [update]);

  return { items, add, remove, retry, clear };
}

/** Textarea (one URL per line, paste is parsed right away) + compact probe rows. */
export function BatchSources({
  items,
  onAdd,
  onRemove,
  onRetry,
  onClear,
  disabled,
}: {
  items: BatchItem[];
  onAdd: (urls: string[]) => void;
  onRemove: (url: string) => void;
  onRetry: (url: string) => void;
  onClear: () => void;
  disabled?: boolean;
}) {
  const id = useId();
  const [text, setText] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);
  const room = MAX_BATCH_URLS - items.length;

  const ingest = (raw: string): string => {
    const parsed = parseUrlList(
      raw,
      items.map((i) => i.url),
    );
    const accepted = parsed.urls.slice(0, Math.max(0, room));
    const overflow = parsed.urls.length - accepted.length;
    if (accepted.length) onAdd(accepted);
    const notes: string[] = [];
    if (parsed.invalid.length) notes.push(`${parsed.invalid.length} line${parsed.invalid.length === 1 ? " isn't a" : "s aren't"} valid URL${parsed.invalid.length === 1 ? "" : "s"}`);
    if (parsed.duplicates) notes.push(`${parsed.duplicates} duplicate${parsed.duplicates === 1 ? "" : "s"} skipped`);
    if (overflow > 0) notes.push(`${overflow} over the ${MAX_BATCH_URLS}-URL limit`);
    setFeedback(notes.length ? `${notes.join(" · ")}.` : null);
    // keep only what couldn't be added so the user can fix it
    return parsed.invalid.join("\n");
  };

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = e.clipboardData.getData("text");
    if (!pasted || !/https?:\/\/|www\.|youtu/i.test(pasted)) return;
    e.preventDefault();
    const el = e.currentTarget;
    const merged = el.value.slice(0, el.selectionStart) + pasted + el.value.slice(el.selectionEnd);
    setText(ingest(merged));
  };

  const okCount = items.filter(isImportable).length;
  const probing = items.filter((i) => i.status === "probing" || i.status === "pending").length;

  return (
    <div className="space-y-3">
      <div className="space-y-2">
        <label htmlFor={id} className="text-[13px] font-medium">
          Video URLs <span className="font-normal text-muted-foreground">(one per line)</span>
        </label>
        <Textarea
          id={id}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onPaste={onPaste}
          disabled={disabled || room <= 0}
          rows={4}
          spellCheck={false}
          placeholder={"https://www.youtube.com/watch?v=…\nhttps://www.youtube.com/watch?v=…"}
          className="min-h-24 resize-y font-mono text-[13px]"
        />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-muted-foreground" aria-live="polite">
            {feedback ?? "Pasted links are added automatically. Each video is checked for rights before import."}
          </p>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={disabled || !text.trim() || room <= 0}
            onClick={() => setText(ingest(text))}
          >
            <ListPlus aria-hidden />
            Add URLs
          </Button>
        </div>
      </div>

      {items.length ? (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span aria-live="polite">
              {items.length} URL{items.length === 1 ? "" : "s"} · {okCount} ready
              {probing ? ` · checking ${probing}…` : ""}
            </span>
            <Button type="button" variant="ghost" size="xs" onClick={onClear} disabled={disabled}>
              Clear all
            </Button>
          </div>
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface-2/30">
            {items.map((item) => (
              <BatchRow key={item.url} item={item} onRemove={() => onRemove(item.url)} onRetry={() => onRetry(item.url)} disabled={disabled} />
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function BatchRow({
  item,
  onRemove,
  onRetry,
  disabled,
}: {
  item: BatchItem;
  onRemove: () => void;
  onRetry: () => void;
  disabled?: boolean;
}) {
  const m = item.status === "ok" ? item.data.metadata : null;
  const blocked = item.status === "ok" && !item.data.rights.download_permitted;
  const err = item.status === "error" ? describeSourceError(item.error) : null;
  return (
    <li className="flex items-center gap-3 px-3 py-2">
      <div className="relative w-20 shrink-0 sm:w-24">
        <Thumbnail src={m?.thumbnail_url} alt="" className="aspect-video rounded-md border border-border" />
        {m?.duration ? (
          <span className="absolute right-1 bottom-1 rounded bg-black/75 px-1 font-mono text-[9.5px] text-white tabular-nums">
            {formatDuration(m.duration)}
          </span>
        ) : null}
      </div>
      <div className="min-w-0 flex-1 space-y-1">
        <p className={cn("truncate text-[13px] font-medium", !m && "font-mono text-xs font-normal text-muted-foreground")}>
          {m?.title ?? item.url}
        </p>
        <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
          {item.status === "pending" || item.status === "probing" ? (
            <span className="inline-flex items-center gap-1">
              <Loader2 className="size-3 animate-spin" aria-hidden />
              {item.status === "pending" ? "Waiting…" : "Checking video…"}
            </span>
          ) : null}
          {item.status === "ok" ? (
            <>
              <LicenseBadge rights={item.data.rights} />
              {blocked ? (
                <span className="inline-flex items-center gap-1 text-destructive">
                  <Ban className="size-3" aria-hidden />
                  {item.data.rights.blocking_reason ?? "Can't be imported"}
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 text-success">
                  <CheckCircle2 className="size-3" aria-hidden />
                  Ready
                </span>
              )}
              {m?.author ? <span className="truncate">{m.author}</span> : null}
            </>
          ) : null}
          {err ? (
            <span className="inline-flex min-w-0 items-center gap-1 text-destructive" title={err.description}>
              <AlertTriangle className="size-3 shrink-0" aria-hidden />
              <span className="truncate">{err.title}</span>
            </span>
          ) : null}
        </div>
      </div>
      {err && err.retryable ? (
        <Button type="button" variant="ghost" size="icon-xs" onClick={onRetry} disabled={disabled} aria-label={`Retry ${item.url}`}>
          <RotateCw aria-hidden />
        </Button>
      ) : null}
      <Button type="button" variant="ghost" size="icon-xs" onClick={onRemove} disabled={disabled} aria-label={`Remove ${m?.title ?? item.url}`}>
        <X aria-hidden />
      </Button>
    </li>
  );
}
