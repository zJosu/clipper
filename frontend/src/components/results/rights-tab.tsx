"use client";

import { AlertTriangle, CheckCircle2, ExternalLink, FileText, Scale, ShieldCheck } from "lucide-react";
import type { ReactNode } from "react";

import { EmptyState } from "@/components/common";
import { LicenseBadge } from "@/components/dashboard/source-card";
import { CopyButton } from "@/components/processing/copy-button";
import { RIGHTS_BASIS_LABELS } from "@/lib/api/constants";
import type { LicenseKind, ProjectRead, RightsBasis } from "@/lib/api/types";
import { formatDateTime } from "@/lib/format";

const LICENSE_KIND_LABELS: Record<LicenseKind, string> = {
  creative_commons: "Creative Commons",
  standard: "Standard license",
  public_domain: "Public domain",
  unknown: "Unknown",
  local_file: "Local file (no platform license)",
};

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-1 py-2.5 text-sm sm:grid-cols-[180px_minmax(0,1fr)] sm:gap-4">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function Panel({ icon: Icon, title, children }: { icon: typeof Scale; title: string; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-border bg-card">
      <h3 className="flex items-center gap-2 border-b border-border px-4 py-3 text-sm font-semibold">
        <Icon className="size-4 text-muted-foreground" aria-hidden />
        {title}
      </h3>
      <div className="px-4 py-1">{children}</div>
    </section>
  );
}

/** License, automatic assessment, the user's declaration and the attribution text. */
export function RightsTab({ project }: { project: ProjectRead }) {
  const { rights, rights_confirmation: conf, attribution } = project;

  return (
    <div className="grid items-start gap-5 lg:grid-cols-2">
      <div className="space-y-5">
        <Panel icon={Scale} title="License & assessment">
          {rights ? (
            <dl className="divide-y divide-border">
              <Row label="License">
                <div className="flex flex-wrap items-center gap-2">
                  <LicenseBadge rights={rights} />
                  {rights.license_url ? (
                    <a
                      href={rights.license_url}
                      target="_blank"
                      rel="noreferrer noopener"
                      className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
                    >
                      Terms
                      <ExternalLink className="size-3" aria-hidden />
                    </a>
                  ) : null}
                </div>
              </Row>
              <Row label="Type">{LICENSE_KIND_LABELS[rights.license_kind]}</Row>
              {rights.claimed_license && rights.claimed_license !== rights.license_kind ? (
                <Row label="Claimed by uploader">
                  {LICENSE_KIND_LABELS[rights.claimed_license]}{" "}
                  <span className="text-xs text-muted-foreground">(unverified, from the description)</span>
                </Row>
              ) : null}
              <Row label="Reuse allowed by license">
                {rights.reuse_allowed_by_license ? (
                  <span className="inline-flex items-center gap-1.5 text-success">
                    <CheckCircle2 className="size-4" aria-hidden /> Yes, with attribution
                  </span>
                ) : (
                  <span className="text-muted-foreground">No — relies on your declaration</span>
                )}
              </Row>
              <Row label="Checked">{formatDateTime(rights.checked_at)}</Row>
              {project.source_url ? (
                <Row label="Source">
                  <a
                    href={project.source_url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex max-w-full items-center gap-1 text-primary underline-offset-4 hover:underline"
                  >
                    <span className="truncate">{project.source_url}</span>
                    <ExternalLink className="size-3 shrink-0" aria-hidden />
                  </a>
                </Row>
              ) : null}
              {rights.warnings.length > 0 ? (
                <Row label="Warnings">
                  <ul className="space-y-1.5">
                    {rights.warnings.map((w) => (
                      <li key={w} className="flex items-start gap-1.5 text-xs text-muted-foreground">
                        <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
                        {w}
                      </li>
                    ))}
                  </ul>
                </Row>
              ) : null}
            </dl>
          ) : (
            <p className="py-3 text-sm text-muted-foreground">The rights assessment isn&apos;t available yet.</p>
          )}
        </Panel>

        <Panel icon={ShieldCheck} title="Your declaration">
          {conf ? (
            <dl className="divide-y divide-border">
              <Row label="Confirmed">
                {conf.confirmed ? (
                  <span className="inline-flex items-center gap-1.5">
                    <CheckCircle2 className="size-4 text-success" aria-hidden />
                    I own this content or have permission to reuse it
                  </span>
                ) : (
                  "No"
                )}
              </Row>
              <Row label="Basis">{RIGHTS_BASIS_LABELS[conf.basis as RightsBasis] ?? conf.basis}</Row>
              {conf.note ? <Row label="Note"><span className="whitespace-pre-line">{conf.note}</span></Row> : null}
              <Row label="Declared">{formatDateTime(project.rights_confirmed_at)}</Row>
            </dl>
          ) : (
            <p className="py-3 text-sm text-muted-foreground">No declaration recorded.</p>
          )}
        </Panel>
        <p className="px-1 text-xs leading-relaxed text-muted-foreground">
          This assessment is automatic and is not legal advice. A Creative Commons license applied by an uploader
          doesn&apos;t guarantee they hold the rights to everything in the video (music, third-party footage,
          trademarks).
        </p>
      </div>

      <Panel icon={FileText} title="Attribution">
        {attribution ? (
          <div className="space-y-3 py-3">
            <p className="text-xs text-muted-foreground">
              Proposed credit for your posts. It&apos;s exported with every clip as{" "}
              <code className="font-mono">.attribution.txt</code> and can be edited per clip in the editor.
            </p>
            <pre className="max-h-80 overflow-auto rounded-lg border border-border bg-background/60 p-3 font-sans text-[13px] leading-relaxed whitespace-pre-wrap">
              {attribution.text}
            </pre>
            <CopyButton text={attribution.text} label="Copy attribution" variant="outline" size="sm" />
          </div>
        ) : (
          <EmptyState
            icon={FileText}
            variant="plain"
            title="No attribution yet"
            description="It's generated once the source metadata has been fetched."
          />
        )}
      </Panel>
    </div>
  );
}
