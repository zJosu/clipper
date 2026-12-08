"""End-to-end export with real FFmpeg on a synthetic source with a silent gap."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.core.proc import CancelToken
from app.schemas.analysis import AudioSignals, ClipScores, SilenceInterval
from app.schemas.common import ReframeMethod
from app.schemas.editing import ExportSettings, ReframePlan, SubtitleCue, SubtitleTrack, SubtitleWord
from app.schemas.media import MediaInfo
from app.services import export as ex
from app.services import rendering, subtitles

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> MediaInfo:
    d = tmp_path_factory.mktemp("export_src")
    p = d / "src.mp4"
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=10",
                    "-f", "lavfi", "-i", "aevalsrc=if(between(t\\,4\\,6)\\,0\\,0.4*sin(2*PI*330*t)):s=48000:d=10",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(p)], check=True)
    return MediaInfo(path=str(p), duration=10.0, size_bytes=p.stat().st_size, format_name="mp4", width=1280,
                     height=720, fps=30, has_audio=True)


def _track() -> SubtitleTrack:
    return SubtitleTrack(language="en", cues=[
        SubtitleCue(id=1, start=0.5, end=2.0, text="before the gap", words=[
            SubtitleWord(start=0.5, end=1.0, text="before"), SubtitleWord(start=1.0, end=1.4, text="the"),
            SubtitleWord(start=1.4, end=2.0, text="gap")]),
        SubtitleCue(id=2, start=5.5, end=7.0, text="after it", words=[
            SubtitleWord(start=5.5, end=6.2, text="after"), SubtitleWord(start=6.2, end=7.0, text="it")]),
    ])


def test_export_clip_full(source: MediaInfo, tmp_path: Path) -> None:
    audio = AudioSignals(sample_rate=10, mean_db=-20, peak_db=-6,
                         silences=[SilenceInterval(start=4.0, end=6.0)])
    settings = ExportSettings(remove_silences=True, min_silence_s=0.6)
    inp = ex.ExportInput(
        clip_id="abc123", title="Gap test", start=1.0, end=9.0, source=source,
        reframe=ReframePlan(method=ReframeMethod.CENTER), subtitle_track=_track(),
        subtitle_style=subtitles.PRESETS["karaoke_violet"], subtitles_enabled=True, volume=1.0, settings=settings,
        audio_signals=audio, attribution_text="Test source by Someone — CC BY", creator_notes="My commentary",
        out_dir=tmp_path / "exports", slug="Gap test!", project_id="p1",
        scores=ClipScores(interest=70, retention=60, visual_quality=50, hook=40, overall=60),
        source_url="https://example.test/video", license_label="CC BY 4.0",
    )
    fractions: list[float] = []
    out = ex.export_clip(inp, CancelToken(), lambda f, _m: fractions.append(f))
    assert out.video_path.name == "gap-test__abc123.mp4"
    assert (out.width, out.height) == (1080, 1920)
    assert out.removed_silence_s > 1.5
    assert abs(out.duration - (8.0 - out.removed_silence_s)) <= 0.1
    assert out.subtitles_burned
    assert out.srt_path and out.srt_path.read_text().startswith("1\n00:00:00,500 --> ")
    assert out.ass_path and "Poppins ExtraBold" in out.ass_path.read_text()
    assert out.attribution_path and "My commentary" in out.attribution_path.read_text()
    meta = json.loads(out.metadata_path.read_text())
    assert meta["clip_id"] == "abc123" and meta["scores"]["overall"] == 60
    assert meta["source"]["license"] == "CC BY 4.0"
    assert meta["timestamps"] == {"start": 1.0, "end": 9.0, "clip_duration": 8.0, "original_start": 1.0,
                                  "original_end": 9.0}
    assert [(s["start"], s["end"], s["original"]) for s in meta["segments"]] == [(1.0, 9.0, [[1.0, 9.0]])]
    assert meta["subtitles"]["burned"] is True
    assert meta["output"]["video_codec"] == "h264" and meta["output"]["audio_codec"] == "aac"
    assert out.size_bytes == out.video_path.stat().st_size
    assert fractions[-1] == 1.0
    # retimed: second cue moved earlier by the removed silence
    srt = out.srt_path.read_text()
    assert "00:00:04,500" not in srt
    assert not list(out.video_path.parent.glob(".*"))  # no temporary leftovers


def test_export_without_subtitles_or_sidecars(source: MediaInfo, tmp_path: Path) -> None:
    settings = ExportSettings(export_srt=False, export_ass=False, burn_subtitles=True, include_attribution=False,
                              resolution="720p")  # type: ignore[arg-type]
    inp = ex.ExportInput(
        clip_id="z", title="Plain", start=0.0, end=3.0, source=source, reframe=ReframePlan(method=ReframeMethod.FIT),
        subtitle_track=_track(), subtitle_style=subtitles.PRESETS["bold_pop"], subtitles_enabled=True, volume=1.2,
        settings=settings, audio_signals=None, attribution_text="", creator_notes="", out_dir=tmp_path, slug="plain",
        prefer_hw_encoder=False,
    )
    out = ex.export_clip(inp)
    assert out.encoder == "libx264"
    assert (out.width, out.height) == (720, 1280)
    assert out.srt_path is None and out.ass_path is None and out.attribution_path is None
    assert out.subtitles_burned  # burned from a temporary ASS that is removed afterwards
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plain__z.json", "plain__z.mp4"]
    assert rendering.probe_output(out.video_path).audio_codec == "aac"
