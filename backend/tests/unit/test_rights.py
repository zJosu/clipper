from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError, ErrorCode
from app.schemas.common import LicenseKind, RightsBasis, SourceType
from app.schemas.media import RightsConfirmation, SourceMetadata
from app.services.rights import (
    WARN_CC_THIRD_PARTY,
    WARN_DESCRIPTION_CC,
    assess_rights,
    build_attribution,
    description_license_claim,
    validate_confirmation,
)


def _meta(**over: object) -> SourceMetadata:
    base: dict[str, object] = {
        "source_type": SourceType.YOUTUBE,
        "url": "https://www.youtube.com/watch?v=R6MlUcmOul8",
        "video_id": "R6MlUcmOul8",
        "extractor": "youtube",
        "title": "Tears of Steel",
        "author": "Blender",
        "availability": "public",
    }
    base.update(over)
    return SourceMetadata.model_validate(base)


# --------------------------------------------------------------------------- assessment matrix
@pytest.mark.parametrize(
    ("license_", "kind", "reuse", "label_part"),
    [
        ("Creative Commons Attribution license (reuse allowed)", LicenseKind.CREATIVE_COMMONS, True, "CC BY"),
        ("https://creativecommons.org/licenses/by-sa/4.0/", LicenseKind.CREATIVE_COMMONS, True, "CC BY-SA"),
        ("by-nc", LicenseKind.CREATIVE_COMMONS, True, "CC BY-NC"),
        ("Creative Commons Attribution-NoDerivatives", LicenseKind.CREATIVE_COMMONS, False, "CC BY-ND"),
        ("Standard YouTube License", LicenseKind.STANDARD, False, "Standard YouTube License"),
        ("Public Domain", LicenseKind.PUBLIC_DOMAIN, True, "Public domain"),
        ("CC0", LicenseKind.PUBLIC_DOMAIN, True, "Public domain"),
        (None, LicenseKind.UNKNOWN, False, "License could not be verified"),
    ],
)
def test_license_matrix(license_: str | None, kind: LicenseKind, reuse: bool, label_part: str) -> None:
    r = assess_rights(_meta(license=license_))
    assert r.license_kind == kind
    assert r.reuse_allowed_by_license is reuse
    assert label_part in r.license_label
    assert r.requires_user_confirmation is True
    assert r.download_permitted is True
    assert r.warnings
    assert datetime.now(UTC) - r.checked_at < timedelta(seconds=5)


def test_cc_warns_about_third_party_rights_and_youtube_url() -> None:
    r = assess_rights(_meta(license="Creative Commons Attribution license (reuse allowed)"))
    assert WARN_CC_THIRD_PARTY in r.warnings
    assert r.license_url == "https://creativecommons.org/licenses/by/3.0/legalcode"


def test_unknown_with_description_claim() -> None:
    desc = "The film has been released under the Creatieve Commons 3.0 Attribution license. (CC) Blender"
    r = assess_rights(_meta(license=None, description=desc))
    assert r.license_kind == LicenseKind.UNKNOWN
    assert r.claimed_license == LicenseKind.CREATIVE_COMMONS
    assert WARN_DESCRIPTION_CC in r.warnings
    assert r.reuse_allowed_by_license is False


def test_unknown_without_claim() -> None:
    r = assess_rights(_meta(license=None, description="Subscribe for more!"))
    assert r.claimed_license is None
    assert WARN_DESCRIPTION_CC not in r.warnings


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("Licensed CC BY 4.0", LicenseKind.CREATIVE_COMMONS),
        ("https://creativecommons.org/licenses/by/3.0/", LicenseKind.CREATIVE_COMMONS),
        ("This work is in the public domain", LicenseKind.PUBLIC_DOMAIN),
        ("CC0 1.0", LicenseKind.PUBLIC_DOMAIN),
        ("Accessories and occasions", None),
        (None, None),
    ],
)
def test_description_claims(text: str | None, claim: LicenseKind | None) -> None:
    assert description_license_claim(text) == claim


def test_local_file() -> None:
    r = assess_rights(SourceMetadata(source_type=SourceType.LOCAL, title="clip"))
    assert r.license_kind == LicenseKind.LOCAL_FILE
    assert r.download_permitted and r.requires_user_confirmation
    assert not r.reuse_allowed_by_license


@pytest.mark.parametrize(
    ("over", "reason_part"),
    [
        ({"is_live": True}, "Live"),
        ({"availability": "private"}, "private"),
        ({"availability": "needs_auth"}, "signing in"),
        ({"availability": "subscriber_only"}, "members-only"),
        ({"availability": "premium_only"}, "paying"),
    ],
)
def test_blocked_sources(over: dict[str, object], reason_part: str) -> None:
    r = assess_rights(_meta(license="Creative Commons Attribution license (reuse allowed)", **over))
    assert r.download_permitted is False
    assert r.blocking_reason and reason_part in r.blocking_reason
    assert r.warnings[0] == r.blocking_reason
    with pytest.raises(AppError) as ei:
        validate_confirmation(r, RightsConfirmation(confirmed=True, basis=RightsBasis.OWN_CONTENT))
    assert ei.value.code == ErrorCode.DOWNLOAD_NOT_AUTHORIZED


def test_unlisted_is_permitted() -> None:
    assert assess_rights(_meta(availability="unlisted")).download_permitted


# --------------------------------------------------------------------------- confirmation validation
CC = "Creative Commons Attribution license (reuse allowed)"


@pytest.mark.parametrize(
    ("meta_over", "basis", "note", "confirmed", "error"),
    [
        ({"license": CC}, RightsBasis.CREATIVE_COMMONS, "", True, None),
        ({"license": CC}, RightsBasis.OWN_CONTENT, "", False, ErrorCode.RIGHTS_NOT_CONFIRMED),
        ({"license": "Standard YouTube License"}, RightsBasis.CREATIVE_COMMONS, "", True,
         ErrorCode.LICENSE_UNVERIFIABLE),
        ({"license": "Standard YouTube License"}, RightsBasis.OWN_CONTENT, "", True, None),
        ({"license": "Standard YouTube License"}, RightsBasis.EXPLICIT_PERMISSION, "", True, None),
        ({"license": "Standard YouTube License"}, RightsBasis.PUBLIC_DOMAIN, "", True,
         ErrorCode.LICENSE_UNVERIFIABLE),
        ({"license": None, "description": "released under Creative Commons"}, RightsBasis.CREATIVE_COMMONS, "",
         True, None),
        ({"license": None, "description": "nothing here"}, RightsBasis.CREATIVE_COMMONS, "", True,
         ErrorCode.LICENSE_UNVERIFIABLE),
        ({"license": None, "description": "public domain footage"}, RightsBasis.PUBLIC_DOMAIN, "", True, None),
        ({"license": "Public domain"}, RightsBasis.PUBLIC_DOMAIN, "", True, None),
        ({"license": "Creative Commons Attribution-NoDerivatives"}, RightsBasis.CREATIVE_COMMONS, "", True,
         ErrorCode.DOWNLOAD_NOT_AUTHORIZED),
        ({"license": None}, RightsBasis.OTHER, "short", True, ErrorCode.RIGHTS_NOT_CONFIRMED),
        ({"license": None}, RightsBasis.OTHER, "   padded   ", True, ErrorCode.RIGHTS_NOT_CONFIRMED),
        ({"license": None}, RightsBasis.OTHER, "Written agreement with the studio, 2026-11", True, None),
    ],
)
def test_validate_confirmation(
    meta_over: dict[str, object], basis: RightsBasis, note: str, confirmed: bool, error: ErrorCode | None
) -> None:
    rights = assess_rights(_meta(**meta_over))
    conf = RightsConfirmation(confirmed=confirmed, basis=basis, note=note)
    if error is None:
        validate_confirmation(rights, conf)
    else:
        with pytest.raises(AppError) as ei:
            validate_confirmation(rights, conf)
        assert ei.value.code == error


def test_local_files_accept_declared_cc() -> None:
    rights = assess_rights(SourceMetadata(source_type=SourceType.LOCAL, title="tears_of_steel"))
    validate_confirmation(rights, RightsConfirmation(confirmed=True, basis=RightsBasis.CREATIVE_COMMONS))
    with pytest.raises(AppError):
        validate_confirmation(rights, RightsConfirmation(confirmed=False, basis=RightsBasis.OWN_CONTENT))


# --------------------------------------------------------------------------- attribution
def test_attribution_cc() -> None:
    meta = _meta(license=CC)
    att = build_attribution(meta, assess_rights(meta), RightsBasis.CREATIVE_COMMONS)
    assert att.text.startswith('Source: "Tears of Steel" by Blender (https://www.youtube.com/watch?v=R6MlUcmOul8)')
    assert "License: Creative Commons Attribution (CC BY)" in att.text
    assert "Used under a Creative Commons license." in att.text
    assert "Changes:" in att.text
    assert att.author == "Blender" and att.source_url == meta.url


def test_attribution_generic_basis_and_unknown_license() -> None:
    meta = _meta(license=None, description="(CC) Blender Foundation")
    att = build_attribution(meta, assess_rights(meta))
    assert "as stated in the video description (not verified)" in att.text
    assert "authorization declared by the creator" in att.text


def test_attribution_local_without_author() -> None:
    meta = SourceMetadata(source_type=SourceType.LOCAL, title="holiday")
    att = build_attribution(meta, assess_rights(meta))
    assert att.text.startswith('Source: "holiday" — License: Local file')
    assert att.source_url is None


def test_attribution_local_includes_rights_note_and_file_tags() -> None:
    meta = SourceMetadata(source_type=SourceType.LOCAL, title="tos150", author="Blender Foundation",
                          license="(CC) Blender Foundation | mango.blender.org")
    note = "Blender Foundation open movie,\n CC BY 3.0"
    att = build_attribution(meta, assess_rights(meta), RightsBasis.OTHER, note)
    assert att.text.startswith('Source: "tos150" by Blender Foundation — License: Local file')
    assert "file metadata: (CC) Blender Foundation | mango.blender.org" in att.text
    assert "Rights: Blender Foundation open movie, CC BY 3.0." in att.text
    # an own-content note is a private remark, not a credit line
    own = build_attribution(meta, assess_rights(meta), RightsBasis.OWN_CONTENT, "my phone")
    assert "my phone" not in own.text
