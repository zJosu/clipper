"use client";

import { ExternalLink, Loader2, RotateCcw, Save } from "lucide-react";
import Link from "next/link";
import { useId, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { DEFAULT_GENERATION_SETTINGS } from "@/lib/api/constants";
import { useCapabilities, useSettings, useTemplates, useUpdateSettings } from "@/lib/api/hooks";
import type { AppSettings, LlmProvider } from "@/lib/api/types";

import { AppearancePanel } from "./appearance-section";
import { CapabilitiesPanel } from "./capabilities-panel";
import { GenerationSettingsForm } from "./generation-settings-form";

const SERVER_DEFAULT = "__default__";

function Section({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <section className="grid gap-4 border-t border-border pt-8 lg:grid-cols-[260px_minmax(0,1fr)] lg:gap-10">
      <div className="space-y-1">
        <h2 className="text-base font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      <div className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-5">{children}</div>
    </section>
  );
}

function SettingRow({
  label,
  description,
  control,
  htmlFor,
}: {
  label: string;
  description?: ReactNode;
  control: ReactNode;
  htmlFor?: string;
}) {
  return (
    <div className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
      <label htmlFor={htmlFor} className="min-w-0">
        <span className="block text-sm font-medium">{label}</span>
        {description ? <span className="block text-xs text-muted-foreground">{description}</span> : null}
      </label>
      <div className="shrink-0 sm:w-64 sm:[&>*]:w-full">{control}</div>
    </div>
  );
}

/** Model picker: available models plus the current value (even if not available). */
function ModelSelect({
  value,
  onChange,
  models,
  disabled,
  ariaLabel,
  defaultLabel,
  missingLabel = "not installed",
}: {
  value: string | null;
  onChange: (v: string | null) => void;
  models: string[];
  disabled?: boolean;
  ariaLabel: string;
  defaultLabel: string;
  missingLabel?: string;
}) {
  const options = value && !models.includes(value) ? [value, ...models] : models;
  return (
    <Select value={value ?? SERVER_DEFAULT} onValueChange={(v) => onChange(v === SERVER_DEFAULT ? null : v)} disabled={disabled}>
      <SelectTrigger aria-label={ariaLabel} className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="max-h-72">
        <SelectItem value={SERVER_DEFAULT}>{defaultLabel}</SelectItem>
        {options.map((m) => (
          <SelectItem key={m} value={m}>
            <span className="font-mono text-xs">{m}</span>
            {!models.includes(m) ? <span className="text-xs text-warning">{missingLabel}</span> : null}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function SettingsForm({ server }: { server: AppSettings }) {
  const caps = useCapabilities();
  const update = useUpdateSettings();
  const [draft, setDraft] = useState<AppSettings | null>(null);
  const value = draft ?? server;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(server);
  const invalid = value.default_generation.max_duration <= value.default_generation.min_duration;
  const set = <K extends keyof AppSettings>(key: K, v: AppSettings[K]) => setDraft({ ...value, [key]: v });

  const ids = { whisper: useId(), vision: useId(), hw: useId(), resume: useId(), template: useId(), provider: useId() };
  const templates = useTemplates();
  const templateMissing =
    !!value.default_template_id && !!templates.data && !templates.data.some((t) => t.id === value.default_template_id);
  const models = caps.data?.ollama_models ?? [];
  // The saved provider (or the server default reported by /capabilities) decides which model fields are shown.
  const provider: LlmProvider = value.llm_provider ?? caps.data?.llm_provider ?? "ollama";
  const openai = provider === "openai";
  // OpenAI models are listed by the backend only while OpenAI is the active (saved) provider.
  const openaiModels = caps.data?.llm_provider === "openai" ? caps.data.openai_models : [];

  const save = () =>
    update.mutate(value, {
      onSuccess: () => {
        setDraft(null);
        toast.success("Settings saved");
      },
    });

  return (
    <>
      <Section title="Appearance" description="Logo and color theme of the app.">
        <AppearancePanel
          server={server}
          onSaved={(v) => setDraft((d) => (d ? { ...d, logo_variant: v } : d))}
        />
      </Section>

      <Section title="Brand template" description="Template preselected in the generation settings of new projects.">
        <div className="divide-y divide-border">
          <SettingRow
            label="Default template"
            htmlFor={ids.template}
            description={
              <>
                {templateMissing ? "The saved template no longer exists. " : null}
                <Link href="/templates" className="inline-flex items-center gap-1 underline-offset-4 hover:text-foreground hover:underline">
                  Manage templates
                  <ExternalLink className="size-3" aria-hidden />
                </Link>
              </>
            }
            control={
              <Select
                value={value.default_template_id && !templateMissing ? value.default_template_id : SERVER_DEFAULT}
                onValueChange={(v) => set("default_template_id", v === SERVER_DEFAULT ? null : v)}
                disabled={templates.isLoading || templates.isError}
              >
                <SelectTrigger id={ids.template} className="w-full" aria-label="Default template">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={SERVER_DEFAULT}>None</SelectItem>
                  {(templates.data ?? []).map((t) => (
                    <SelectItem key={t.id} value={t.id}>
                      {t.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            }
          />
        </div>
      </Section>

      <Section
        title="AI provider"
        description="Where clips are ranked, titled and described. Transcription (Whisper) always runs on this Mac."
      >
        <div className="divide-y divide-border">
          <SettingRow
            label="Provider"
            htmlFor={ids.provider}
            description={
              openai
                ? "OpenAI API: faster and better at long videos. Paid per use; transcripts and small keyframes are sent to OpenAI."
                : "Local (Ollama): free and private. Slower on long videos and uses 7–10 GB of RAM while analysing."
            }
            control={
              <Select value={provider} onValueChange={(v) => set("llm_provider", v as LlmProvider)}>
                <SelectTrigger id={ids.provider} className="w-full" aria-label="AI provider">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="ollama">Local (Ollama)</SelectItem>
                  <SelectItem value="openai">OpenAI API</SelectItem>
                </SelectContent>
              </Select>
            }
          />
          {openai && caps.data && !caps.data.openai_configured ? (
            <p className="py-3 text-xs text-warning">
              No OpenAI API key found. Add <span className="font-mono">OPENAI_API_KEY=sk-…</span> to the{" "}
              <span className="font-mono">.env</span> file in the Clipper folder and restart the app.
            </p>
          ) : null}
          {openai && caps.data?.llm_provider !== "openai" ? (
            <p className="py-3 text-xs text-muted-foreground">Save to check the key and list the models available to it.</p>
          ) : null}
          <SettingRow
            label="Language model"
            description={
              openai
                ? "Ranks moments, writes titles, hooks, publish texts and translations."
                : `Ranks and titles clips. Default: ${caps.data?.llm_provider === "ollama" ? caps.data.llm.name : "server configuration"}.`
            }
            control={
              openai ? (
                <ModelSelect
                  value={value.openai_llm_model}
                  onChange={(v) => set("openai_llm_model", v)}
                  models={openaiModels}
                  ariaLabel="OpenAI language model"
                  defaultLabel="Server default (gpt-6.2-sol)"
                  missingLabel="not listed"
                />
              ) : (
                <ModelSelect
                  value={value.llm_model}
                  onChange={(v) => set("llm_model", v)}
                  models={models}
                  ariaLabel="Language model"
                  defaultLabel="Server default"
                />
              )
            }
          />
          <SettingRow
            label="Describe keyframes with a vision model"
            description={
              openai
                ? "Adds visual captions to the analysis (up to 40 small frames per video)."
                : "Adds visual captions to the analysis. Slower; useful for videos without dialogue."
            }
            htmlFor={ids.vision}
            control={
              <div className="flex justify-end">
                <Switch id={ids.vision} checked={value.vision_enabled} onCheckedChange={(v) => set("vision_enabled", v)} />
              </div>
            }
          />
          <SettingRow
            label="Vision model"
            description="Must accept images (multimodal)."
            control={
              openai ? (
                <ModelSelect
                  value={value.openai_vision_model}
                  onChange={(v) => set("openai_vision_model", v)}
                  models={openaiModels}
                  disabled={!value.vision_enabled}
                  ariaLabel="OpenAI vision model"
                  defaultLabel="Server default (gpt-6-luna)"
                  missingLabel="not listed"
                />
              ) : (
                <ModelSelect
                  value={value.vision_model}
                  onChange={(v) => set("vision_model", v)}
                  models={models}
                  disabled={!value.vision_enabled}
                  ariaLabel="Vision model"
                  defaultLabel="Server default"
                />
              )
            }
          />
          <SettingRow
            label="Whisper model"
            description="Hugging Face repo of an MLX Whisper model. Downloaded on first use."
            htmlFor={ids.whisper}
            control={
              <Input
                id={ids.whisper}
                value={value.whisper_model ?? ""}
                onChange={(e) => set("whisper_model", e.target.value.trim() ? e.target.value : null)}
                placeholder={caps.data?.whisper.name ?? "mlx-community/whisper-large-v3-turbo"}
                className="font-mono text-xs"
                spellCheck={false}
              />
            }
          />
        </div>
      </Section>

      <Section title="Rendering & jobs" description="How previews and exports are encoded and how jobs recover.">
        <div className="divide-y divide-border">
          <SettingRow
            label="Prefer hardware encoder"
            description={
              caps.data && !caps.data.has_videotoolbox
                ? "VideoToolbox isn't available in this FFmpeg build; libx264 is used."
                : "Use VideoToolbox (fast, cool) and fall back to libx264 if it fails."
            }
            htmlFor={ids.hw}
            control={
              <div className="flex justify-end">
                <Switch id={ids.hw} checked={value.prefer_hw_encoder} onCheckedChange={(v) => set("prefer_hw_encoder", v)} />
              </div>
            }
          />
          <SettingRow
            label="Resume interrupted jobs on startup"
            description="Jobs stopped by quitting the app are re-queued and continue from the cached stages."
            htmlFor={ids.resume}
            control={
              <div className="flex justify-end">
                <Switch id={ids.resume} checked={value.auto_resume} onCheckedChange={(v) => set("auto_resume", v)} />
              </div>
            }
          />
        </div>
      </Section>

      <Section title="Defaults for new projects" description="Pre-filled in “Advanced settings” when you create a project.">
        <GenerationSettingsForm
          value={value.default_generation}
          onChange={(g) => set("default_generation", g)}
          disabled={update.isPending}
        />
        <div className="mt-6 flex justify-end border-t border-border pt-4">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => set("default_generation", DEFAULT_GENERATION_SETTINGS)}
            disabled={JSON.stringify(value.default_generation) === JSON.stringify(DEFAULT_GENERATION_SETTINGS)}
          >
            <RotateCcw aria-hidden />
            Restore factory defaults
          </Button>
        </div>
      </Section>

      {/* sticky save bar */}
      <div
        className={`sticky bottom-4 z-20 flex justify-center transition-[opacity,transform] duration-200 ${
          dirty ? "translate-y-0 opacity-100" : "pointer-events-none translate-y-2 opacity-0"
        }`}
        aria-hidden={!dirty}
      >
        <div className="flex items-center gap-3 rounded-xl border border-border bg-popover py-1.5 pr-1.5 pl-4">
          <p className="text-sm">{invalid ? "Max duration must exceed min duration" : "Unsaved changes"}</p>
          <Button variant="ghost" size="sm" onClick={() => setDraft(null)} disabled={update.isPending} tabIndex={dirty ? 0 : -1}>
            Discard
          </Button>
          <Button size="sm" onClick={save} disabled={update.isPending || invalid} tabIndex={dirty ? 0 : -1}>
            {update.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Save aria-hidden />}
            Save
          </Button>
        </div>
      </div>
    </>
  );
}

/** /settings — system capabilities + editable AppSettings (PUT /api/settings). */
export function SettingsView() {
  const settings = useSettings();
  return (
    <div className="space-y-8">
      <CapabilitiesPanel />
      {settings.isPending ? (
        <div className="space-y-4 border-t border-border pt-8" role="status" aria-label="Loading settings">
          <Skeleton className="h-40 rounded-xl" />
          <Skeleton className="h-64 rounded-xl" />
        </div>
      ) : settings.isError ? (
        <ErrorState error={settings.error} onRetry={() => void settings.refetch()} retrying={settings.isFetching} />
      ) : (
        <SettingsForm server={settings.data} />
      )}
    </div>
  );
}
