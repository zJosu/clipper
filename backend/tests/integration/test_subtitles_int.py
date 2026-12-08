"""libass really renders our fonts and weights (static TTFs in Settings.fonts_dir, no system fallback)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.schemas.editing import SubtitleCue, SubtitleTrack
from app.services import rendering
from app.services import subtitles as st

pytestmark = pytest.mark.integration


def _render(ass: Path) -> tuple[np.ndarray, str]:
    s = get_settings()
    fonts = rendering.escape_filter_value(str(s.fonts_dir))
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-loglevel", "verbose", "-f", "lavfi", "-i", "color=black:s=1080x1920:d=1",
         "-vf", f"subtitles=filename={rendering.escape_filter_value(str(ass))}:fontsdir={fonts}",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True, check=True,
    )
    return np.frombuffer(proc.stdout, dtype=np.uint8).reshape(1920, 1080), proc.stderr.decode(errors="replace")


@pytest.mark.skipif(not rendering.has_libass(), reason="FFmpeg without libass")
@pytest.mark.parametrize("family", list(st.FONT_FAMILIES))
def test_family_weights_resolve_to_static_files(tmp_path: Path, family: str) -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=5, text="HELLO WORLD")])
    ink: dict[int, int] = {}
    for weight in (400, 800):
        style = st.PRESETS["minimal"].model_copy(update={"font_family": family, "font_weight": weight,
                                                         "outline_width": 0, "shadow_depth": 0, "font_size": 100})
        font = st.resolve_ass_font(family, weight)
        assert font.file is not None, f"no static file for {family}"
        ass = tmp_path / f"{weight}.ass"
        ass.write_text(st.to_ass(track, style, 1080, 1920))
        frame, log = _render(ass)
        chosen = re.findall(r"fontselect: \(([^,]+), \d+, \d\) -> ([^,]+),", log)
        assert chosen, log[-2000:]
        assert all(Path(font.file).stem == ps for _name, ps in chosen), (font, chosen)
        ink[weight] = int((frame > 128).sum())
        assert ink[weight] > 1000
    if family in ("Montserrat", "Inter", "Poppins"):
        assert ink[800] > ink[400] * 1.15, ink  # heavier weight really renders heavier


@pytest.mark.skipif(not rendering.has_libass(), reason="FFmpeg without libass")
@pytest.mark.parametrize("preset", list(st.PRESETS))
def test_presets_use_their_font(tmp_path: Path, preset: str) -> None:
    style = st.PRESETS[preset]
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=5, text="Preset check")])
    ass = tmp_path / "p.ass"
    ass.write_text(st.to_ass(track, style, 1080, 1920))
    frame, log = _render(ass)
    font = st.resolve_ass_font(style.font_family, style.font_weight)
    assert font.weight == style.font_weight
    assert f"-> {Path(font.file or '').stem}," in log
    assert int((frame > 128).sum()) > 500
