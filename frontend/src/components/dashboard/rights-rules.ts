import type { RightsAssessment, RightsBasis } from "@/lib/api/types";

/** Minimum note length the backend requires for basis "other" (services/rights.py). */
export const OTHER_NOTE_MIN = 10;

export interface RightsDraft {
  confirmed: boolean;
  basis: RightsBasis | null;
  note: string;
}

export const EMPTY_RIGHTS: RightsDraft = { confirmed: false, basis: null, note: "" };

/** Why a basis cannot be chosen for this source (mirrors backend validate_confirmation), or null. */
export function basisUnavailableReason(basis: RightsBasis, rights: RightsAssessment | null): string | null {
  if (!rights || rights.license_kind === "local_file") return null;
  if (basis === "creative_commons") {
    const cc = rights.license_kind === "creative_commons" || rights.claimed_license === "creative_commons";
    if (!cc) return "No Creative Commons license was found for this video.";
    if (rights.license_kind === "creative_commons" && !rights.reuse_allowed_by_license)
      return "This license doesn't allow derivative works.";
  }
  if (basis === "public_domain") {
    const pd = rights.license_kind === "public_domain" || rights.claimed_license === "public_domain";
    if (!pd) return "Nothing indicates this video is in the public domain.";
  }
  return null;
}

export function isRightsDraftValid(draft: RightsDraft, rights: RightsAssessment | null): boolean {
  if (!draft.confirmed || !draft.basis) return false;
  if (basisUnavailableReason(draft.basis, rights)) return false;
  if (draft.basis === "other" && draft.note.trim().length < OTHER_NOTE_MIN) return false;
  return true;
}
