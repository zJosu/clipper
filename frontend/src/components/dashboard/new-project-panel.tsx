"use client";

import { ArrowRight, ChevronDown, Loader2, RotateCw, Scissors, SlidersHorizontal } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useRef, useState, type ClipboardEvent, type ReactNode } from "react";
import { toast } from "sonner";

import { GenerationSettingsForm } from "@/components/settings/generation-settings-form";
import { summarizeSettings } from "@/components/settings/summary";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { isApiError } from "@/lib/api/client";
import { DEFAULT_GENERATION_SETTINGS } from "@/lib/api/constants";
import {
  useBatchCreateProjects,
  useCreateProject,
  useProbeSource,
  useSettings,
  useStoryboard,
  useUploadFile,
} from "@/lib/api/hooks";
import type { GenerationSettings, ProbeResponse, ProjectSource, StoryboardRequest, TimeRange } from "@/lib/api/types";
import { useNewProjectFocus } from "@/lib/new-project";
import { cn } from "@/lib/utils";

import { BatchSources, isImportable, useBatchProbes } from "./batch-sources";
import { InstructionsField } from "./instructions-field";
import { RangePicker } from "./range-picker";
import { EMPTY_RIGHTS, isRightsDraftValid, RightsConfirmationForm, type RightsDraft } from "./rights-confirmation";
import { SourceCard, UploadCard } from "./source-card";
import { describeSourceError, type FriendlyError } from "./source-errors";
import { looksLikeUrl, normalizeSourceUrl } from "./source-url";
import { SourceBar } from "./source-bar";
import { parseUrlList } from "./url-list";

/** Inline error block with optional retry. */
function InlineError({ error, onRetry }: { error: FriendlyError; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="flex animate-fade-in items-start gap-3 rounded-lg border border-destructive/25 bg-destructive/8 px-3 py-2.5 text-sm"
    >
      <div className="min-w-0 flex-1">
        <p className="font-medium text-foreground">{error.title}</p>
        <p className="mt-0.5 text-xs break-words text-muted-foreground">{error.description}</p>
      </div>
      {onRetry && error.retryable ? (
        <Button size="sm" variant="outline" onClick={onRetry}>
          <RotateCw aria-hidden />
          Retry
        </Button>
      ) : null}
    </div>
  );
}

/** Dashboard hero: source (URL or upload) → instructions → settings → rights → Generate clips. */
export function NewProjectPanel() {
  const router = useRouter();
  const urlRef = useRef<HTMLInputElement>(null);
  useNewProjectFocus(urlRef);

  // ---- source: URL probe
  const [url, setUrl] = useState("");
  const [urlError, setUrlError] = useState<string | null>(null);
  const [probed, setProbed] = useState<{ url: string; data: ProbeResponse } | null>(null);
  const probe = useProbeSource();
  const probeAbort = useRef<AbortController | null>(null);

  // ---- source: upload
  const upload = useUploadFile();
  const [uploadRejected, setUploadRejected] = useState<string | null>(null);

  // ---- options
  const [instructions, setInstructions] = useState("");
  const [rights, setRights] = useState<RightsDraft>(EMPTY_RIGHTS);
  const settingsQuery = useSettings();
  const [settingsOverride, setSettingsOverride] = useState<GenerationSettings | null>(null);
  const serverDefaults = settingsQuery.data
    ? {
        ...settingsQuery.data.default_generation,
        // the default brand template (Settings → Brand template) is preselected unless the defaults name one
        template_id: settingsQuery.data.default_generation.template_id ?? settingsQuery.data.default_template_id,
      }
    : DEFAULT_GENERATION_SETTINGS;
  const settings = settingsOverride ?? serverDefaults;
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const create = useCreateProject({ silent: true });

  // ---- v2: mode (single / multiple URLs), optional source ranges
  const [mode, setMode] = useState<"single" | "batch">("single");
  const batch = useBatchProbes();
  const createBatch = useBatchCreateProjects({ silent: true });
  const [rangesOn, setRangesOn] = useState(false);
  const [ranges, setRanges] = useState<TimeRange[]>([]);
  const resetRanges = () => {
    setRangesOn(false);
    setRanges([]);
  };

  // ------------------------------------------------------------------ actions
  const runProbe = (raw: string) => {
    const normalized = normalizeSourceUrl(raw);
    if (!normalized) {
      setUrlError(raw.trim() ? "Enter a valid http(s) video URL." : "Paste a YouTube or video URL first.");
      return;
    }
    if (probed?.url === normalized) return;
    setUrlError(null);
    setUploadRejected(null);
    upload.reset();
    setProbed(null);
    setRights(EMPTY_RIGHTS);
    create.reset();
    probeAbort.current?.abort();
    resetRanges();
    const controller = new AbortController();
    probeAbort.current = controller;
    probe.mutate(
      { url: normalized, signal: controller.signal },
      { onSuccess: (data) => { if (!controller.signal.aborted) setProbed({ url: normalized, data }); } },
    );
  };

  const clearUrlSource = () => {
    probeAbort.current?.abort();
    probe.reset();
    setProbed(null);
    setUrl("");
    setRights(EMPTY_RIGHTS);
    create.reset();
    resetRanges();
    urlRef.current?.focus();
  };

  const onUrlChange = (value: string) => {
    setUrl(value);
    setUploadRejected(null);
    setUrlError(null);
    probeAbort.current?.abort();
    probe.reset();
    if (probed && normalizeSourceUrl(value) !== probed.url) {
      setProbed(null);
      setRights(EMPTY_RIGHTS);
    }
  };

  const onPaste = (e: ClipboardEvent<HTMLInputElement>) => {
    const text = e.clipboardData.getData("text").trim();
    const input = e.currentTarget;
    const replacingAll = input.selectionStart === 0 && input.selectionEnd === input.value.length;
    const parsed = parseUrlList(text, batch.items.map(item => item.url));
    if ((replacingAll || !input.value.trim()) && parsed.urls.length > 1) {
      e.preventDefault();
      clearUrlSource();
      setMode("batch");
      batch.add(parsed.urls);
      return;
    }
    if (!text || !looksLikeUrl(text) || !(replacingAll || input.value.trim() === "")) return;
    e.preventDefault();
    setUrl(text);
    runProbe(text);
  };

  const startUpload = (file: File) => {
    probeAbort.current?.abort();
    probe.reset();
    setProbed(null);
    setUrl("");
    setUrlError(null);
    setUploadRejected(null);
    setRights(EMPTY_RIGHTS);
    create.reset();
    resetRanges();
    void upload.start(file);
  };

  // ------------------------------------------------------------------ derived
  const uploadState = upload.state;
  const uploadReady = uploadState.status === "done" && uploadState.result.media_info !== null;
  let source: ProjectSource | null = null;
  if (uploadState.status === "done" && uploadReady) source = { type: "upload", upload_id: uploadState.result.id };
  else if (probed && probed.data.rights.download_permitted) source = { type: "url", url: probed.url };

  const sourceDuration =
    uploadState.status === "done"
      ? (uploadState.result.media_info?.duration ?? null)
      : (probed?.data.metadata.duration ?? null);
  const storyboardRequest: StoryboardRequest | null =
    rangesOn && source ? (source.type === "url" ? { url: source.url } : { upload_id: source.upload_id }) : null;
  const storyboard = useStoryboard(storyboardRequest);
  const rangeDuration = storyboard.data?.duration ?? sourceDuration;
  const rangesMissing = rangesOn && ranges.length === 0;

  const assessment = uploadState.status !== "idle" ? null : (probed?.data.rights ?? null);
  const hasSourceCandidate = uploadState.status !== "idle" || !!probed;
  const rightsOk = isRightsDraftValid(rights, assessment);
  const canGenerate =
    !!source && rightsOk && !rangesMissing && settings.max_duration > settings.min_duration && !create.isPending;

  const blocker = !source
    ? probe.isPending
      ? "Fetching video details…"
      : uploadState.status === "uploading"
        ? "Waiting for the upload to finish…"
        : probed && !probed.data.rights.download_permitted
          ? "This video can't be imported."
          : "Add a video URL or a local file to start."
    : !rights.confirmed || !rights.basis
      ? "Confirm your rights to the video to continue."
      : !rightsOk
        ? "Complete the rights declaration."
        : rangesMissing
          ? "Select at least one range, or turn off “Process only part of the video”."
          : null;

  const generate = () => {
    if (!source || !rights.basis || !canGenerate) return;
    create.mutate(
      {
        source,
        instructions: instructions.trim(),
        settings: { ...settings, ranges: rangesOn ? ranges : [] },
        rights_confirmation: { confirmed: rights.confirmed, basis: rights.basis, note: rights.note.trim() },
      },
      { onSuccess: (project) => router.push(`/projects/${project.id}`) },
    );
  };

  // ------------------------------------------------------------------ batch
  const batchUrls = batch.items.filter(isImportable).map((i) => i.url);
  const batchPending = batch.items.some((i) => i.status === "pending" || i.status === "probing");
  const batchRightsOk = isRightsDraftValid(rights, null);
  const canGenerateBatch =
    !batchPending && batchUrls.length > 0 && batchRightsOk && settings.max_duration > settings.min_duration && !createBatch.isPending;
  const batchBlocker =
    batch.items.length === 0
      ? "Paste one or more video URLs."
      : batchPending
        ? "Checking the videos…"
        : batchUrls.length === 0
          ? "None of the URLs can be imported."
          : !rights.confirmed || !rights.basis
            ? "Confirm your rights to these videos to continue."
            : !batchRightsOk
              ? "Complete the rights declaration."
              : null;

  const generateBatch = () => {
    if (!rights.basis || !canGenerateBatch) return;
    createBatch.mutate(
      {
        urls: batchUrls,
        instructions: instructions.trim(),
        settings: { ...settings, ranges: [] },
        rights_confirmation: { confirmed: rights.confirmed, basis: rights.basis, note: rights.note.trim() },
      },
      {
        onSuccess: (result) => {
          const n = result.projects.length;
          if (n) toast.success(`${n} project${n === 1 ? "" : "s"} queued`, { description: "They are processed one after another." });
          for (const e of result.errors) toast.error(e.error.message, { description: e.url });
          if (n) {
            batch.clear();
            router.push("/queue");
          }
        },
      },
    );
  };

  const probeError =
    probe.isError && !(isApiError(probe.error) && probe.error.isCancelled) ? describeSourceError(probe.error) : null;

  const showModes = mode === "batch" || !!normalizeSourceUrl(url) || hasSourceCandidate;
  const showOptions = mode === "batch" ? batch.items.length > 0 : !!source || uploadState.status === "uploading";
  const changeMode = (value: string) => {
    setRights(EMPTY_RIGHTS);
    setMode(value === "batch" ? "batch" : "single");
    if (value === "batch") {
      const first = normalizeSourceUrl(url);
      if (first && !batch.items.some(item => item.url === first)) batch.add([first]);
    }
  };

  return (
    <section aria-label="New project" className="mx-auto mt-7 max-w-[660px] space-y-5">
      <Tabs value={mode} onValueChange={changeMode} className="gap-3">
        {showModes && <TabsList aria-label="Source mode" className="mx-auto">
          <TabsTrigger value="single">Single video</TabsTrigger>
          <TabsTrigger value="batch">Multiple URLs</TabsTrigger>
        </TabsList>}
        <TabsContent value="batch" className="space-y-3 rounded-2xl border border-border bg-card p-4">
          <BatchSources
            items={batch.items}
            onAdd={batch.add}
            onRemove={batch.remove}
            onRetry={batch.retry}
            onClear={batch.clear}
            disabled={createBatch.isPending}
          />
        </TabsContent>
        <TabsContent value="single" className="space-y-6">
          <div className="space-y-3">
            {!probed && uploadState.status === "idle" && (
              <SourceBar inputRef={urlRef} url={url} busy={probe.isPending} invalid={!!urlError || !!probeError}
                onChange={onUrlChange} onPaste={onPaste} onSubmit={() => runProbe(url)}
                onFile={startUpload} onReject={setUploadRejected} />
            )}
            {uploadRejected && <p role="alert" className="text-sm text-destructive">{uploadRejected}</p>}
            {urlError ? <p className="animate-fade-in text-xs text-destructive">{urlError}</p> : null}
            {probeError ? <InlineError error={probeError} onRetry={() => runProbe(url)} /> : null}

            {probe.isPending ? (
              <div className="flex gap-3.5 rounded-xl border border-border bg-surface-2/30 p-3" role="status" aria-label="Fetching video details">
                <Skeleton className="aspect-video w-36 shrink-0 rounded-lg sm:w-48" />
                <div className="flex-1 space-y-2 py-1">
                  <Skeleton className="h-4 w-4/5" />
                  <Skeleton className="h-3 w-1/3" />
                  <Skeleton className="h-3 w-1/2" />
                  <p className="pt-1 text-xs text-muted-foreground">Fetching metadata and license…</p>
                </div>
              </div>
            ) : probed ? (
              <SourceCard probe={probed.data} onClear={clearUrlSource} />
            ) : null}

            {uploadState.status !== "idle" ? (
              <UploadCard
                state={uploadState}
                onCancel={upload.cancel}
                onRetry={() => void upload.start(uploadState.file)}
                onClear={() => {
                  upload.reset();
                  setRights(EMPTY_RIGHTS);
                  resetRanges();
                }}
              />
            ) : null}
          </div>

          {source && rangeDuration ? (
            <RangeSection
              on={rangesOn}
              onToggle={(v) => {
                setRangesOn(v);
                if (!v) setRanges([]);
              }}
            >
              <RangePicker
                duration={rangeDuration}
                value={ranges}
                onChange={setRanges}
                storyboard={storyboard.data}
                storyboardLoading={storyboard.isFetching}
                storyboardError={storyboard.isError ? storyboard.error.message : null}
                onRetryStoryboard={() => void storyboard.refetch()}
                disabled={create.isPending}
              />
            </RangeSection>
          ) : null}
        </TabsContent>
      </Tabs>

      {!showModes && <p className="text-center text-xs tracking-wide text-muted-foreground">Runs on your Mac · free · no uploads</p>}
      {showOptions && <div className="space-y-5 rounded-2xl border border-border bg-card p-4 sm:p-6">
        <InstructionsField value={instructions} onChange={setInstructions} />

        <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen} className="rounded-xl border border-border">
          <CollapsibleTrigger asChild>
            <button
              type="button"
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-left transition-colors duration-150 outline-none hover:bg-surface-2/40 focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              <SlidersHorizontal className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium">Advanced settings</span>
                <span className="mt-0.5 block text-xs text-muted-foreground">
                  {summarizeSettings(settings).join(" · ")}
                </span>
              </span>
              <ChevronDown
                className={cn("size-4 shrink-0 text-muted-foreground transition-transform duration-200", advancedOpen && "rotate-180")}
                aria-hidden
              />
            </button>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <div className="border-t border-border px-4 py-5">
              <GenerationSettingsForm value={settings} onChange={setSettingsOverride} />
              {settingsOverride ? (
                <div className="mt-5 flex justify-end">
                  <Button variant="ghost" size="sm" onClick={() => setSettingsOverride(null)}>
                    <RotateCw aria-hidden />
                    Reset to defaults
                  </Button>
                </div>
              ) : null}
            </div>
          </CollapsibleContent>
        </Collapsible>

        {mode === "single" && hasSourceCandidate && (source || uploadState.status === "uploading") ? (
          <RightsConfirmationForm value={rights} onChange={setRights} rights={assessment} disabled={create.isPending} />
        ) : null}
        {mode === "batch" && batch.items.length > 0 ? (
          <RightsConfirmationForm value={rights} onChange={setRights} rights={null} disabled={createBatch.isPending} plural />
        ) : null}

        {mode === "single" && create.isError ? (
          <InlineError error={describeSourceError(create.error)} onRetry={generate} />
        ) : null}
        {mode === "batch" && createBatch.isError ? (
          <InlineError error={describeSourceError(createBatch.error)} onRetry={generateBatch} />
        ) : null}

        {/* ---------------------------------------------------------------- submit */}
        <div className="flex flex-col-reverse items-stretch gap-3 border-t border-border pt-5 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-xs text-muted-foreground" aria-live="polite">
            {(mode === "single" ? blocker : batchBlocker) ??
              (mode === "single"
                ? "Ready. Processing runs locally — you can leave this page while it works."
                : `Ready. ${batchUrls.length} project${batchUrls.length === 1 ? "" : "s"} will be queued and processed one after another.`)}
          </p>
          {mode === "single" ? (
            <Button
              size="lg"
              onClick={generate}
              disabled={!canGenerate}
              className="h-10 rounded-xl px-5 text-sm"
            >
              {create.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <ArrowRight aria-hidden />}
              {create.isPending ? "Creating project…" : "Generate clips"}
            </Button>
          ) : (
            <Button
              size="lg"
              onClick={generateBatch}
              disabled={!canGenerateBatch}
              className="h-10 rounded-xl px-5 text-sm"
            >
              {createBatch.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <ArrowRight aria-hidden />}
              {createBatch.isPending
                ? "Creating projects…"
                : batchUrls.length
                  ? `Generate ${batchUrls.length} project${batchUrls.length === 1 ? "" : "s"}`
                  : "Generate projects"}
            </Button>
          )}
        </div>
      </div>}
    </section>
  );
}

/** "Process only part of the video" switch (off by default) wrapping the RangePicker. */
function RangeSection({
  on,
  onToggle,
  children,
}: {
  on: boolean;
  onToggle: (v: boolean) => void;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <div className={cn("rounded-xl border transition-colors duration-200", on ? "border-primary/30 bg-primary/[0.03]" : "border-border")}>
      <div className="flex items-center gap-3 px-4 py-3">
        <Scissors className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <label htmlFor={id} className="min-w-0 flex-1 cursor-pointer">
          <span className="block text-[13px] font-medium">Process only part of the video</span>
          <span className="block text-xs text-muted-foreground">
            Pick one or more ranges; only those parts are downloaded and analyzed.
          </span>
        </label>
        <Switch id={id} checked={on} onCheckedChange={onToggle} />
      </div>
      {on ? <div className="border-t border-border px-4 py-4">{children}</div> : null}
    </div>
  );
}
