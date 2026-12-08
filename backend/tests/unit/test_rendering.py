"""Render command construction (no FFmpeg execution except the cached capability probes)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import AppError
from app.schemas.analysis import SilenceInterval
from app.schemas.common import AspectRatio, ReframeMethod, Resolution
from app.schemas.editing import ReframePlan, RenderSpec
from app.services import rendering as rd


@pytest.mark.parametrize(
    ("aspect", "res", "size"),
    [
        (AspectRatio.VERTICAL, Resolution.P1080, (1080, 1920)),
        (AspectRatio.SQUARE, Resolution.P1080, (1080, 1080)),
        (AspectRatio.PORTRAIT, Resolution.P1080, (1080, 1350)),
        (AspectRatio.LANDSCAPE, Resolution.P1080, (1920, 1080)),
        (AspectRatio.VERTICAL, Resolution.P720, (720, 1280)),
        (AspectRatio.VERTICAL, Resolution.P2160, (2160, 3840)),
        (AspectRatio.PORTRAIT, Resolution.P720, (720, 900)),
        (AspectRatio.LANDSCAPE, Resolution.P2160, (3840, 2160)),
    ],
)
def test_output_size(aspect: AspectRatio, res: Resolution, size: tuple[int, int]) -> None:
    assert rd.output_size(aspect, res) == size


def test_preview_size() -> None:
    assert rd.preview_size(AspectRatio.VERTICAL) == (540, 960)
    assert rd.preview_size(AspectRatio.SQUARE) == (540, 540)
    assert rd.preview_size(AspectRatio.PORTRAIT) == (544, 680)  # exact 4:5 with even sides
    assert rd.preview_size(AspectRatio.LANDSCAPE) == (960, 540)


def test_keep_segments_from_silences() -> None:
    sil = [SilenceInterval(start=101.0, end=102.0), SilenceInterval(start=104.0, end=104.3),
           SilenceInterval(start=108.5, end=112.0), SilenceInterval(start=50, end=60)]
    keep = rd.keep_segments_from_silences(sil, 100.0, 110.0, 0.6)
    pad = rd.SILENCE_PAD_S
    assert keep == [(0.0, round(1.0 + pad, 3)), (round(2.0 - pad, 3), round(8.5 + pad, 3))]
    assert rd.keep_segments_from_silences([], 0, 10, 0.6) is None
    assert rd.keep_segments_from_silences([SilenceInterval(start=0, end=10)], 0, 10, 0.6) is None
    # leading silence at the clip start is cut without padding
    keep2 = rd.keep_segments_from_silences([SilenceInterval(start=0, end=2)], 0, 10, 0.6)
    assert keep2 == [(round(2 - pad, 3), 10.0)]


def _spec(**kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path="/src/video.mp4", source_width=1920, source_height=1080, source_fps=29.97,
        source_has_audio=True, start=12.5, end=42.5, output_path="/out/clip.mp4", out_width=1080,
        out_height=1920, fps=29.97, reframe=ReframePlan(method=ReframeMethod.CENTER),
        encoder="h264_videotoolbox",
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


def test_build_args_videotoolbox_export() -> None:
    args = rd.build_render_args(_spec())
    assert args[:6] == ["-ss", "12.500", "-t", "30.000", "-i", "/src/video.mp4"]
    fc = args[args.index("-filter_complex") + 1]
    assert fc.startswith("[0:v]null[vin];[vin]crop=w=606:h=1080:x=657:y=0")
    assert "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[ain]" in fc
    assert "[ain]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]" in fc
    assert "subtitles" not in fc
    joined = " ".join(args)
    assert "-c:v h264_videotoolbox -b:v 10.0M" in joined and "-profile:v high" in joined
    assert "-pix_fmt yuv420p" in joined and "-movflags +faststart" in joined
    assert "-c:a aac -b:a 192k" in joined and "-r 29.97" in joined
    assert args[-1] == "/out/clip.mp4"


def test_build_args_preview_libx264_no_audio_volume() -> None:
    args = rd.build_render_args(_spec(encoder="libx264", preview=True, out_width=540, out_height=960,
                                      source_has_audio=False, volume=0.5))
    joined = " ".join(args)
    assert "-f lavfi -t 30.000 -i anullsrc=channel_layout=stereo:sample_rate=48000" in joined
    fc = args[args.index("-filter_complex") + 1]
    assert "[1:a]aformat" in fc and "loudnorm" not in fc and "volume=0.500" in fc
    assert "-preset veryfast -crf 26" in joined and "-b:a 96k" in joined


def test_build_args_bitrates() -> None:
    assert "-b:v 2.5M" in " ".join(rd.build_render_args(_spec(preview=True, out_width=540, out_height=960)))
    assert "-b:v 35.0M" in " ".join(rd.build_render_args(_spec(out_width=2160, out_height=3840)))
    assert "-b:v 6.0M" in " ".join(rd.build_render_args(_spec(out_width=720, out_height=1280)))
    assert "-b:v 4.0M" in " ".join(rd.build_render_args(_spec(video_bitrate_mbps=4.0)))
    x264 = " ".join(rd.build_render_args(_spec(encoder="libx264")))
    assert "-preset medium -crf 20" in x264


def test_build_args_silence_removal_and_subtitles(tmp_path: Path) -> None:
    ass = tmp_path / "it's: a [test], dir" / "subs.ass"
    ass.parent.mkdir()
    ass.write_text("[Script Info]\n")
    spec = _spec(keep_segments=[(0.0, 5.0), (7.5, 30.0)], ass_path=str(ass), fonts_dir="/fonts dir")
    args = rd.build_render_args(spec)
    fc = args[args.index("-filter_complex") + 1]
    assert "[vr]split=2[vsp0][vsp1]" in fc and "[ain]asplit=2[asp0][asp1]" in fc
    assert "[vsp1]trim=start=7.500:end=30.000,setpts=PTS-STARTPTS[vk1]" in fc
    assert "[vk0][ak0][vk1][ak1]concat=n=2:v=1:a=1[vcat][acat]" in fc
    assert "[vcat]subtitles=filename=" in fc and ":fontsdir=/fonts dir,format=yuv420p[vout]" in fc
    assert "it\\\\\\'s\\\\: a \\[test\\]\\, dir" in fc
    assert args[args.index("-t", 6) + 1] == "27.500"  # output duration after removal


def test_escape_filter_value() -> None:
    assert rd.escape_filter_value("/a/b.ass") == "/a/b.ass"
    assert rd.escape_filter_value("C:x") == "C\\\\:x"
    assert rd.escape_filter_value("it's") == "it\\\\\\'s"
    assert rd.escape_filter_value("a,b;c[d]") == "a\\,b\\;c\\[d\\]"


def test_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(AppError):
        rd.build_render_args(_spec(end=12.5))
    with pytest.raises(AppError):
        rd.build_render_args(_spec(ass_path=str(tmp_path / "missing.ass")))
    with pytest.raises(AppError):
        rd.build_render_args(_spec(keep_segments=[(5.0, 2.0)]))


def test_spec_hash(tmp_path: Path) -> None:
    a = _spec()
    assert rd.spec_hash(a) == rd.spec_hash(a.model_copy(update={"output_path": "/elsewhere.mp4"}))
    assert rd.spec_hash(a) != rd.spec_hash(a.model_copy(update={"volume": 0.8}))
    ass = tmp_path / "s.ass"
    ass.write_text("one")
    h1 = rd.spec_hash(_spec(ass_path=str(ass)))
    ass.write_text("two")
    assert rd.spec_hash(_spec(ass_path=str(ass))) != h1


def test_output_duration() -> None:
    assert rd.output_duration(_spec()) == pytest.approx(30.0)
    assert rd.output_duration(_spec(keep_segments=[(0, 1), (2, 4)])) == pytest.approx(3.0)
