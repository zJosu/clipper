"""ExportService guards (no FFmpeg run)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import AppError, ErrorCode
from app.schemas.editing import ExportSettings, ReframePlan, SubtitleCue, SubtitleTrack
from app.schemas.media import MediaInfo
from app.services import export as ex
from app.services import rendering, subtitles


def _inp(tmp_path: Path, **kw: object) -> ex.ExportInput:
    base: dict[str, object] = dict(
        clip_id="c1", title="My clip", start=1.0, end=5.0,
        source=MediaInfo(path=str(tmp_path / "src.mp4"), duration=10, size_bytes=1, format_name="mp4", width=1280,
                         height=720, fps=30, has_audio=True),
        reframe=ReframePlan(), subtitle_track=SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1, text="hi")]),
        subtitle_style=subtitles.PRESETS["bold_pop"], subtitles_enabled=True, volume=1.0,
        settings=ExportSettings(), audio_signals=None, attribution_text="Attr", creator_notes="",
        out_dir=tmp_path / "out", slug="My clip",
    )
    base.update(kw)
    return ex.ExportInput(**base)  # type: ignore[arg-type]


def test_insufficient_disk_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "disk_free_bytes", lambda _p=None: 10 * 1024**2)
    with pytest.raises(AppError) as ei:
        ex.export_clip(_inp(tmp_path))
    assert ei.value.code == ErrorCode.INSUFFICIENT_DISK_SPACE
    assert ei.value.recoverable


def test_burn_without_libass_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rendering, "has_libass", lambda: False)
    called: list[object] = []
    monkeypatch.setattr(rendering, "render", lambda *a, **k: called.append(a))
    with pytest.raises(AppError) as ei:
        ex.export_clip(_inp(tmp_path))
    assert ei.value.code == ErrorCode.FFMPEG_MISSING
    assert "libass" in ei.value.message
    assert not called


def test_invalid_range(tmp_path: Path) -> None:
    with pytest.raises(AppError):
        ex.export_clip(_inp(tmp_path, start=5.0, end=5.0))
    with pytest.raises(AppError):
        ex.export_clip(_inp(tmp_path, start=11.0, end=12.0))


def test_attribution_body() -> None:
    inp = _inp(Path("/tmp"), creator_notes="My analysis", source_url="https://x.test/v",
               license_label="CC BY 3.0")
    body = ex._attribution_body(inp)
    assert body.startswith("Attr\n")
    assert "Source: https://x.test/v" in body and "License: CC BY 3.0" in body
    assert body.rstrip().endswith("Creator notes:\nMy analysis")
