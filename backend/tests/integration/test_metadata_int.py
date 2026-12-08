"""Network / real-media tests for metadata, rights and import.

Run: ``uv run pytest -m integration tests/integration/test_metadata_int.py``
(the full download test is additionally marked ``slow``).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.config import REPO_DIR, get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.common import LicenseKind, RightsBasis, SourceType
from app.schemas.media import RightsConfirmation
from app.services.importer import import_local, import_url, make_source_thumbnail
from app.services.metadata import fetch_metadata, media_key_for_url, probe_media
from app.services.rights import assess_rights, build_attribution, validate_confirmation

TEARS_URL = "https://www.youtube.com/watch?v=R6MlUcmOul8"  # Blender "Tears of Steel", CC BY 3.0
TEST_MEDIA = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def tears_meta():  # type: ignore[no-untyped-def]
    try:
        return fetch_metadata("https://youtu.be/R6MlUcmOul8?list=PLx&t=5")
    except AppError as exc:
        if exc.code == ErrorCode.DOWNLOAD_FAILED and exc.recoverable:
            pytest.skip(f"network unavailable: {exc.message}")
        raise


def test_fetch_metadata_tears_of_steel(tears_meta) -> None:  # type: ignore[no-untyped-def]
    m = tears_meta
    assert m.source_type == SourceType.YOUTUBE
    assert m.url == TEARS_URL
    assert m.video_id == "R6MlUcmOul8"
    assert "Tears of Steel" in m.title
    assert m.author == "Blender"
    assert m.duration and 700 < m.duration < 760
    assert m.width and m.height and m.width >= 1280
    assert m.fps and m.fps > 20
    assert m.filesize_approx and m.filesize_approx > 10_000_000
    assert not m.is_live
    assert media_key_for_url(m) == "yt-R6MlUcmOul8"


def test_rights_for_tears_of_steel(tears_meta) -> None:  # type: ignore[no-untyped-def]
    r = assess_rights(tears_meta)
    assert r.download_permitted and r.requires_user_confirmation
    if tears_meta.license is None:  # what yt-dlp currently reports for YouTube
        assert r.license_kind == LicenseKind.UNKNOWN
        assert r.claimed_license == LicenseKind.CREATIVE_COMMONS  # description: "Creatieve Commons ... (CC)"
    else:
        assert r.license_kind == LicenseKind.CREATIVE_COMMONS
    validate_confirmation(r, RightsConfirmation(confirmed=True, basis=RightsBasis.CREATIVE_COMMONS))
    att = build_attribution(tears_meta, r, RightsBasis.CREATIVE_COMMONS)
    assert "Blender" in att.text and TEARS_URL in att.text


def test_import_url_cancellation_cleans_up(tears_meta, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    token = CancelToken()
    events: list[tuple[float, str]] = []

    def progress(fraction: float, message: str = "") -> None:
        events.append((fraction, message))
        if fraction > 0.01:
            token.cancel()

    with pytest.raises(CancelledError):
        import_url(tears_meta.url or TEARS_URL, tears_meta, tmp_path, token, progress)
    assert any(f > 0 for f, _ in events), "real byte progress was reported before cancelling"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.slow
def test_import_url_full_download(tears_meta, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    events: list[tuple[float, str]] = []
    path = import_url(tears_meta.url or TEARS_URL, tears_meta, tmp_path, None,
                      lambda f, m="": events.append((f, m)))
    assert path.name.startswith("source.") and path.suffix in (".mp4", ".mkv")
    fractions = [f for f, _ in events]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    info = probe_media(path)
    assert info.has_audio and info.width >= 1280 and abs(info.duration - (tears_meta.duration or 0)) < 2
    thumb = make_source_thumbnail(path, tmp_path / "thumbnail.jpg", info.duration, tears_meta.thumbnail_url)
    assert thumb.read_bytes()[:3] == b"\xff\xd8\xff"
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name, "thumbnail.jpg"]


def test_fetch_metadata_unavailable_video() -> None:
    with pytest.raises(AppError) as ei:
        fetch_metadata("https://www.youtube.com/watch?v=aaaaaaaaaaa")
    if ei.value.code == ErrorCode.DOWNLOAD_FAILED and ei.value.recoverable:
        pytest.skip(f"network / rate limited: {ei.value.message}")
    assert ei.value.code == ErrorCode.VIDEO_UNAVAILABLE


@pytest.mark.skipif(not TEST_MEDIA.is_file(), reason="test media not downloaded")
def test_probe_and_import_test_media(tmp_path: Path) -> None:
    info = probe_media(TEST_MEDIA)
    assert info.width >= 1200 and info.height >= 500
    assert info.has_audio and info.duration > 600
    # slice instead of copying 370 MB around
    clip = tmp_path / "tears_30s.mov"
    import subprocess

    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-ss", "60", "-i",
                    str(TEST_MEDIA), "-t", "30", "-c", "copy", str(clip)], check=True)
    dest = import_local(clip, tmp_path / "media", None, lambda f, m="": None)
    assert dest.suffix == ".mov" and probe_media(dest).duration == pytest.approx(30, abs=1.0)
    thumb = make_source_thumbnail(dest, tmp_path / "media" / "thumbnail.jpg", 30.0, None)
    assert thumb.is_file()
    shutil.rmtree(tmp_path / "media")
