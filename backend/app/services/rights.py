"""Rights assessment, authorization validation and attribution proposals.

Nothing here is legal advice: the assessment only reports what the platform declares and always requires the
user's explicit confirmation of their authorization basis.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

from app.core.errors import AppError, ErrorCode
from app.logging_setup import ctx
from app.schemas.common import LicenseKind, RightsBasis, SourceType
from app.schemas.media import Attribution, RightsAssessment, RightsConfirmation, SourceMetadata

log = logging.getLogger(__name__)

YOUTUBE_CC_BY_URL = "https://creativecommons.org/licenses/by/3.0/legalcode"

WARN_CC_THIRD_PARTY = (
    "A Creative Commons license declared by the uploader does not guarantee they own every right in the video "
    "(music, third-party footage, trademarks, people's likeness). Check the content before publishing."
)
WARN_CC_ATTRIBUTION = "CC BY requires crediting the author, linking the source and license, and indicating changes."
WARN_CC_NC = "This license forbids commercial use (NonCommercial): monetized publications are not allowed."
WARN_CC_SA = "This license is ShareAlike: your clips must be published under the same license."
WARN_CC_ND = (
    "This license forbids derivative works (NoDerivatives): trimmed, reframed or subtitled clips are adaptations; "
    "you need explicit permission from the rights holder."
)
WARN_STANDARD = (
    "Standard license: reuse requires that this is your own content or that you have explicit permission "
    "from the rights holder."
)
WARN_UNKNOWN = (
    "The platform did not report a license. Treat the video as all-rights-reserved unless you own it or have "
    "explicit permission."
)
WARN_DESCRIPTION_CC = "The description claims a Creative Commons license (unverified)."
WARN_DESCRIPTION_PD = "The description claims the video is public domain / CC0 (unverified)."
WARN_PD = "Public-domain declarations by uploaders are not verified; third-party material may still be protected."
WARN_LOCAL = "Local file: make sure you own it or have permission from the rights holders before publishing clips."

_CC_RE = re.compile(
    r"creat\w*\s*commons|creativecommons\.org|\bcc[\s-]?by\b|\(cc\)|\bcc[\s-]+(?:3|4|2)\.0\b|\bcc license",
    re.I,
)
_PD_RE = re.compile(r"public[\s-]?domain|\bcc0\b|creativecommons\.org/publicdomain", re.I)
_CC_URL_RE = re.compile(r"https?://creativecommons\.org/[\w/.-]+", re.I)

BASIS_LABELS: dict[RightsBasis, str] = {
    RightsBasis.OWN_CONTENT: "the creator's own content",
    RightsBasis.EXPLICIT_PERMISSION: "explicit permission from the rights holder",
    RightsBasis.CREATIVE_COMMONS: "a Creative Commons license",
    RightsBasis.PUBLIC_DOMAIN: "public domain",
    RightsBasis.OTHER: "authorization declared by the creator",
}

_BLOCKING_AVAILABILITY: dict[str, str] = {
    "private": "The video is private.",
    "needs_auth": "The video requires signing in (age-restricted or account-gated).",
    "premium_only": "The video is only available to paying subscribers.",
    "subscriber_only": "The video is members-only.",
}

_MIN_OTHER_NOTE = 10


def _cc_variant(text: str) -> tuple[str, bool, bool, bool]:
    """Return (short label, nc, nd, sa) for a CC license string."""
    low = text.lower().replace("_", "-")
    nc = bool(re.search(r"non[\s-]?commercial|\bnc\b|-nc\b|by-nc", low))
    nd = bool(re.search(r"no[\s-]?deriv|\bnd\b|-nd\b|by-nd", low))
    sa = bool(re.search(r"share[\s-]?alike|\bsa\b|-sa\b|by-sa", low))
    parts = ["BY"] + (["NC"] if nc else []) + (["ND"] if nd else []) + (["SA"] if sa else [])
    return "CC " + "-".join(parts), nc, nd, sa


def description_license_claim(description: str | None) -> LicenseKind | None:
    """Detect an (unverified) license claim in free text, tolerant of typos like "Creatieve Commons"."""
    if not description:
        return None
    if _PD_RE.search(description):
        return LicenseKind.PUBLIC_DOMAIN
    if _CC_RE.search(description):
        return LicenseKind.CREATIVE_COMMONS
    return None


def _blocking_reason(meta: SourceMetadata) -> str | None:
    if meta.is_live:
        return "Live streams cannot be imported; wait until the recording is published."
    avail = (meta.availability or "").lower()
    return _BLOCKING_AVAILABILITY.get(avail)


def assess_rights(meta: SourceMetadata) -> RightsAssessment:
    """Assess the declared license and whether downloading is permitted at all. Always requires confirmation."""
    now = datetime.now(UTC)
    blocking = _blocking_reason(meta)
    warnings: list[str] = []
    claimed: LicenseKind | None = None

    if meta.source_type == SourceType.LOCAL:
        kind, label, url, reuse = LicenseKind.LOCAL_FILE, "Local file (rights declared by the user)", None, False
        warnings.append(WARN_LOCAL)
    else:
        raw = (meta.license or "").strip()
        low = raw.lower()
        if raw and (_PD_RE.search(raw)):
            kind, label, reuse = LicenseKind.PUBLIC_DOMAIN, "Public domain (declared by the uploader)", True
            m = _CC_URL_RE.search(raw)
            url = m.group(0) if m else None
            warnings.append(WARN_PD)
        elif raw and (_CC_RE.search(raw) or re.match(r"^by(?:-(?:nc|nd|sa))*$", low)):
            short, nc, nd, sa = _cc_variant(raw)
            kind = LicenseKind.CREATIVE_COMMONS
            label = f"Creative Commons Attribution ({short})"
            m = _CC_URL_RE.search(raw)
            if m:
                url = m.group(0)
            elif (meta.extractor or "").startswith("youtube") and short == "CC BY":
                url = YOUTUBE_CC_BY_URL  # YouTube's CC option is CC BY 3.0
            else:
                url = None
            reuse = not nd
            warnings.append(WARN_CC_THIRD_PARTY)
            warnings.append(WARN_CC_ATTRIBUTION)
            if nc:
                warnings.append(WARN_CC_NC)
            if sa:
                warnings.append(WARN_CC_SA)
            if nd:
                warnings.append(WARN_CC_ND)
        elif raw:
            kind, label, url, reuse = LicenseKind.STANDARD, raw, None, False
            warnings.append(WARN_STANDARD)
        else:
            kind, label, url, reuse = LicenseKind.UNKNOWN, "License could not be verified", None, False
            warnings.append(WARN_UNKNOWN)
            claimed = description_license_claim(meta.description)
            if claimed == LicenseKind.CREATIVE_COMMONS:
                warnings.append(WARN_DESCRIPTION_CC)
                warnings.append(WARN_CC_THIRD_PARTY)
            elif claimed == LicenseKind.PUBLIC_DOMAIN:
                warnings.append(WARN_DESCRIPTION_PD)

    if blocking:
        warnings.insert(0, blocking)
    assessment = RightsAssessment(
        license_kind=kind,
        license_label=label,
        license_url=url,
        reuse_allowed_by_license=reuse,
        requires_user_confirmation=True,
        download_permitted=blocking is None,
        blocking_reason=blocking,
        warnings=warnings,
        checked_at=now,
        claimed_license=claimed,
    )
    log.info(
        "rights assessed",
        extra=ctx(source_type=meta.source_type.value, license_kind=kind.value, reuse=reuse,
                  download_permitted=assessment.download_permitted, claimed=claimed.value if claimed else None),
    )
    return assessment


def validate_confirmation(rights: RightsAssessment, conf: RightsConfirmation) -> None:
    """Raise unless the user's declaration is acceptable for this source.

    - ``confirmed`` must be true (``RIGHTS_NOT_CONFIRMED``)
    - sources that cannot be downloaded at all are refused (``DOWNLOAD_NOT_AUTHORIZED``)
    - ``creative_commons`` / ``public_domain`` need a matching platform license or description claim
      (``LICENSE_UNVERIFIABLE`` otherwise); local files have no platform metadata, so the user's declaration is
      accepted there
    - ``other`` needs a note of at least 10 characters
    """
    if not conf.confirmed:
        raise AppError(
            ErrorCode.RIGHTS_NOT_CONFIRMED,
            "You must confirm that you own this content or are authorized to reuse it",
        )
    if not rights.download_permitted:
        raise AppError(
            ErrorCode.DOWNLOAD_NOT_AUTHORIZED,
            rights.blocking_reason or "This source cannot be downloaded",
            details={"blocking_reason": rights.blocking_reason},
        )
    local = rights.license_kind == LicenseKind.LOCAL_FILE
    if conf.basis == RightsBasis.CREATIVE_COMMONS and not local:
        matches = (
            rights.license_kind == LicenseKind.CREATIVE_COMMONS
            or rights.claimed_license == LicenseKind.CREATIVE_COMMONS
        )
        if not matches:
            raise AppError(
                ErrorCode.LICENSE_UNVERIFIABLE,
                "No Creative Commons license was found for this video. Choose 'own content' or "
                "'explicit permission' if you are authorized to reuse it.",
                details={"license_kind": rights.license_kind.value, "basis": conf.basis.value},
            )
        if rights.license_kind == LicenseKind.CREATIVE_COMMONS and not rights.reuse_allowed_by_license:
            raise AppError(
                ErrorCode.DOWNLOAD_NOT_AUTHORIZED,
                "This Creative Commons license does not allow derivative works. Choose 'explicit permission' "
                "if the rights holder authorized you.",
                details={"license_kind": rights.license_kind.value, "license_label": rights.license_label},
            )
    if conf.basis == RightsBasis.PUBLIC_DOMAIN and not local:
        matches = (
            rights.license_kind == LicenseKind.PUBLIC_DOMAIN
            or rights.claimed_license == LicenseKind.PUBLIC_DOMAIN
        )
        if not matches:
            raise AppError(
                ErrorCode.LICENSE_UNVERIFIABLE,
                "Nothing indicates this video is in the public domain. Choose 'own content' or "
                "'explicit permission' if you are authorized to reuse it.",
                details={"license_kind": rights.license_kind.value, "basis": conf.basis.value},
            )
    if conf.basis == RightsBasis.OTHER and len(conf.note.strip()) < _MIN_OTHER_NOTE:
        raise AppError(
            ErrorCode.RIGHTS_NOT_CONFIRMED,
            f"Describe your authorization (at least {_MIN_OTHER_NOTE} characters) when choosing 'other'",
            details={"field": "note", "min_length": _MIN_OTHER_NOTE},
        )


def build_attribution(
    meta: SourceMetadata, rights: RightsAssessment, basis: RightsBasis | None = None, note: str | None = None
) -> Attribution:
    """Editable attribution proposal: title, author, source URL, license (+ basis when known).

    For local files the copyright/license container tag is quoted, and the user's rights note (e.g. "Blender
    Foundation, CC BY 3.0") is included for every basis except own content, since it usually carries the credit
    the license requires.
    """
    title = meta.title.strip() or "Untitled video"
    parts = [f'Source: "{title}"']
    if meta.author:
        parts.append(f" by {meta.author}")
    if meta.url:
        parts.append(f" ({meta.url})")
    line = "".join(parts)
    if rights.license_kind == LicenseKind.UNKNOWN and rights.claimed_license == LicenseKind.CREATIVE_COMMONS:
        license_part = "License: Creative Commons, as stated in the video description (not verified)"
    elif rights.license_kind == LicenseKind.UNKNOWN and rights.claimed_license == LicenseKind.PUBLIC_DOMAIN:
        license_part = "License: public domain, as stated in the video description (not verified)"
    elif rights.license_kind == LicenseKind.UNKNOWN:
        license_part = "License: not reported by the platform"
    else:
        license_part = f"License: {rights.license_label}"
    if rights.license_url:
        license_part += f" ({rights.license_url})"
    if meta.source_type == SourceType.LOCAL and meta.license:
        license_part += f"; file metadata: {meta.license.strip()}"
    lines = [f"{line} — {license_part}."]
    clean_note = " ".join((note or "").split())
    if clean_note and basis != RightsBasis.OWN_CONTENT:
        lines.append(f"Rights: {clean_note.rstrip('.')}.")
    if basis is not None:
        lines.append(f"Used under {BASIS_LABELS[basis]}.")
    else:
        lines.append("Used with the authorization declared by the creator.")
    if rights.license_kind == LicenseKind.CREATIVE_COMMONS or rights.claimed_license == LicenseKind.CREATIVE_COMMONS:
        lines.append("Changes: excerpted and edited from the original.")
    return Attribution(
        title=title,
        author=meta.author,
        source_url=meta.url,
        license_label=rights.license_label,
        text=" ".join(lines),
    )
