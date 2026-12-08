"use client";

import { ShieldCheck } from "lucide-react";
import { useId } from "react";

import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { LIMITS, RIGHTS_BASES, RIGHTS_BASIS_LABELS } from "@/lib/api/constants";
import type { RightsAssessment, RightsBasis } from "@/lib/api/types";

import { basisUnavailableReason, OTHER_NOTE_MIN, type RightsDraft } from "./rights-rules";

export { EMPTY_RIGHTS, isRightsDraftValid, OTHER_NOTE_MIN, type RightsDraft } from "./rights-rules";
import { cn } from "@/lib/utils";

const BASIS_HINTS: Record<RightsBasis, string> = {
  own_content: "You created it or hold its copyright.",
  explicit_permission: "The rights holder authorized you to reuse it.",
  creative_commons: "Published under a license that allows reuse and derivatives.",
  public_domain: "No copyright applies to this work.",
  other: "Describe your authorization below.",
};

export interface RightsConfirmationFormProps {
  value: RightsDraft;
  onChange: (v: RightsDraft) => void;
  rights: RightsAssessment | null;
  disabled?: boolean;
  /** Several sources share this declaration (Multiple URLs mode). */
  plural?: boolean;
}

/** Required declaration of authorization before importing a source. */
export function RightsConfirmationForm({ value, onChange, rights, disabled, plural }: RightsConfirmationFormProps) {
  const checkId = useId();
  const noteId = useId();
  const showCcNote = rights?.license_kind === "creative_commons" || rights?.claimed_license === "creative_commons";
  const noteTooShort = value.basis === "other" && value.note.trim().length < OTHER_NOTE_MIN;

  return (
    <fieldset
      disabled={disabled}
      className={cn(
        "space-y-4 rounded-xl border p-4 transition-colors duration-200",
        value.confirmed && value.basis ? "border-primary/30 bg-primary/[0.04]" : "border-border bg-surface-2/30",
      )}
    >
      <legend className="sr-only">Rights confirmation</legend>
      <div className="flex items-start gap-3">
        <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-2 text-primary">
          <ShieldCheck className="size-4" aria-hidden />
        </div>
        <div className="space-y-1">
          <p className="text-sm font-medium">Confirm your rights to {plural ? "these videos" : "this video"}</p>
          <p className="text-xs leading-relaxed text-muted-foreground">
            Clipper only processes content you are allowed to reuse. Your declaration is stored with{" "}
            {plural ? "every project (each video is still checked on its own)" : "the project"} and included in the
            attribution of every exported clip.
            {showCcNote ? (
              <>
                {" "}
                <span className="text-foreground/80">
                  A Creative Commons license applied by the uploader doesn&apos;t guarantee they hold all the rights
                  (music, third-party footage, trademarks).
                </span>
              </>
            ) : null}
          </p>
        </div>
      </div>

      <div className="flex items-start gap-3 rounded-lg border border-border bg-background/40 px-3 py-2.5">
        <Checkbox
          id={checkId}
          checked={value.confirmed}
          onCheckedChange={(c) => onChange({ ...value, confirmed: c === true })}
          className="mt-0.5"
          aria-required
        />
        <label htmlFor={checkId} className="cursor-pointer text-sm leading-snug">
          I own {plural ? "these videos" : "this content"} or have permission to reuse {plural ? "them" : "it"}
        </label>
      </div>

      <div className="space-y-2">
        <p className="text-xs font-medium text-muted-foreground" id={`${checkId}-basis`}>
          Basis of authorization
        </p>
        <div
          role="radiogroup"
          aria-labelledby={`${checkId}-basis`}
          aria-required
          className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3"
        >
          {RIGHTS_BASES.map((basis) => {
            const reason = basisUnavailableReason(basis, rights);
            const selected = value.basis === basis;
            return (
              <button
                key={basis}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={disabled || !!reason}
                title={reason ?? undefined}
                onClick={() => onChange({ ...value, basis })}
                className={cn(
                  "flex items-start gap-2.5 rounded-lg border px-3 py-2 text-left transition-colors duration-150 outline-none",
                  "focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-45",
                  selected
                    ? "border-primary/60 bg-primary/8"
                    : "border-border hover:border-foreground/15 hover:bg-surface-2/60",
                )}
              >
                <span
                  className={cn(
                    "mt-0.5 flex size-3.5 shrink-0 items-center justify-center rounded-full border transition-colors",
                    selected ? "border-primary bg-primary" : "border-input",
                  )}
                  aria-hidden
                >
                  {selected ? <span className="size-1.5 rounded-full bg-primary-foreground" /> : null}
                </span>
                <span className="min-w-0">
                  <span className="block text-[13px] font-medium">{RIGHTS_BASIS_LABELS[basis]}</span>
                  <span className="block text-[11px] leading-snug text-muted-foreground">
                    {reason ?? BASIS_HINTS[basis]}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="space-y-1.5">
        <label htmlFor={noteId} className="text-xs font-medium text-muted-foreground">
          Note {value.basis === "other" ? "(required)" : "(optional)"}
        </label>
        <Textarea
          id={noteId}
          value={value.note}
          onChange={(e) => onChange({ ...value, note: e.target.value.slice(0, LIMITS.rightsNoteMaxLength) })}
          placeholder="e.g. License agreement with the channel owner, dated 2026-11-02"
          rows={2}
          aria-invalid={noteTooShort && value.note.length > 0 ? true : undefined}
          className="min-h-14 resize-y"
        />
        {noteTooShort ? (
          <p className="text-[11px] text-muted-foreground">
            Describe your authorization in at least {OTHER_NOTE_MIN} characters.
          </p>
        ) : null}
      </div>
    </fieldset>
  );
}
