"""Real FFmpeg renders on synthetic lavfi sources (and one real Tears of Steel clip)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.config import REPO_DIR, get_settings
from app.core.proc import CancelToken, run_ffmpeg
from app.schemas.analysis import InterestPoint, SilenceInterval, VisualSample, VisualSignals
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.editing import (
    CropKeyframe,
    ReframePlan,
    RenderSpec,
    SplitRegion,
    SubtitleCue,
    SubtitleTrack,
    SubtitleWord,
)
from app.services import reframing as rf
from app.services import rendering as rd
from app.services import subtitles as st

pytestmark = pytest.mark.integration

FF = get_settings().ffmpeg_bin
TEARS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"


def _ff(*args: str) -> None:
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("render_media")
    av = d / "av.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(av))
    still = d / "still.png"
    _ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=1", "-frames:v", "1", "-update", "1", str(still))
    static = d / "static_noaudio.mp4"
    _ff("-loop", "1", "-framerate", "30", "-t", "6", "-i", str(still), "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "4", "-pix_fmt", "yuv420p", str(static))
    gapped = d / "gapped.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=6",
        "-f", "lavfi", "-i", "aevalsrc=if(between(t\\,2\\,4)\\,0\\,0.4*sin(2*PI*440*t)):s=48000:d=6",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(gapped))
    return {"av": av, "still": still, "static": static, "gapped": gapped, "dir": d}


def _spec(src: Path, out: Path, **kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path=str(src), source_width=1280, source_height=720, source_fps=30, source_has_audio=True,
        start=1.0, end=7.0, output_path=str(out), out_width=1080, out_height=1920, fps=30,
        reframe=ReframePlan(method=ReframeMethod.CENTER), encoder=rd.choose_encoder(), normalize_audio=True,
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


def _frame_gray(video: Path, t: float, size: tuple[int, int] | None = None) -> np.ndarray:
    vf = ["-vf", f"scale={size[0]}:{size[1]}:flags=area"] if size else []
    out = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.4f}", "-i", str(video),
                          "-frames:v", "1", *vf, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         check=True, capture_output=True).stdout
    w, h = size or (1080, 1920)
    return np.frombuffer(out, dtype=np.uint8).reshape(h, w)


def _check(path: Path, duration: float) -> rd.OutputProbe:
    info = rd.probe_output(path)
    assert (info.width, info.height) == (1080, 1920)
    assert info.video_codec == "h264" and info.audio_codec == "aac" and info.pix_fmt == "yuv420p"
    assert abs(info.duration - duration) <= 0.1, info
    return info


def _smart_plan() -> ReframePlan:
    samples = [VisualSample(t=1 + i / 5, motion=0.2, sharpness=0.5, brightness=0.5, colorfulness=0.5,
                            interest=InterestPoint(x=0.25 if i < 10 else 0.75, y=0.5, weight=0.9))
               for i in range(30)]
    vis = VisualSignals(sample_rate=5, width=320, height=180, samples=samples)
    plan = rf.plan_reframe(ReframeMethod.SMART, 1.0, 7.0, vis, 1280, 720, AspectRatio.VERTICAL)
    assert len(plan.keyframes) >= 2
    return plan


PLANS = {
    "center": lambda: ReframePlan(method=ReframeMethod.CENTER),
    "smart": _smart_plan,
    "manual": lambda: ReframePlan(method=ReframeMethod.MANUAL, zoom=1.2, keyframes=[
        CropKeyframe(t=0, x=0.1, y=0.3), CropKeyframe(t=2.5, x=0.9, y=0.7), CropKeyframe(t=5, x=0.5)]),
    "fit": lambda: ReframePlan(method=ReframeMethod.FIT, background_blur=60),
    "split": lambda: ReframePlan(method=ReframeMethod.SPLIT, split_top=SplitRegion(x=0.7, y=0.0, w=0.3, h=0.4),
                                 split_bottom=SplitRegion(x=0.1, y=0.2, w=0.8, h=0.8), split_ratio=0.4),
}


@pytest.mark.parametrize("method", list(PLANS))
def test_render_every_method(media: dict[str, Path], tmp_path: Path, method: str) -> None:
    out = tmp_path / f"{method}.mp4"
    spec = _spec(media["av"], out, reframe=PLANS[method]())
    fractions: list[float] = []
    rd.render(spec, CancelToken(), lambda f, _m: fractions.append(f))
    _check(out, 6.0)
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    thumb = rd.make_thumbnail(out, tmp_path / f"{method}.jpg", 1.0)
    assert thumb.stat().st_size > 1000


def test_ffmpeg_reports_intermediate_progress() -> None:
    # A hardware render can finish before FFmpeg's first progress interval. Pace
    # this short input in real time so there is an intermediate report to parse.
    fractions: list[float] = []
    run_ffmpeg(
        ["-re", "-f", "lavfi", "-i", "color=size=64x64:rate=25:duration=2", "-f", "null", "-"],
        duration=2, progress=lambda value, _message: fractions.append(value),
    )
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    assert any(0 < value < 1 for value in fractions)


@pytest.mark.parametrize("encoder", ["h264_videotoolbox", "libx264"])
def test_both_encoders(media: dict[str, Path], tmp_path: Path, encoder: str) -> None:
    if not rd.encoder_works(encoder):
        pytest.skip(f"{encoder} not available")
    out = tmp_path / f"{encoder}.mp4"
    rd.render(_spec(media["av"], out, encoder=encoder, end=4.0), None)
    _check(out, 3.0)
    prev = tmp_path / f"{encoder}_preview.mp4"
    rd.render(_spec(media["av"], prev, encoder=encoder, end=4.0, preview=True, out_width=540, out_height=960))
    info = rd.probe_output(prev)
    assert (info.width, info.height) == (540, 960) and abs(info.duration - 3.0) <= 0.1


def test_subtitles_are_burned(media: dict[str, Path], tmp_path: Path) -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0.2, end=2.8, text="burned in words", words=[
        SubtitleWord(start=0.2, end=1.0, text="burned"), SubtitleWord(start=1.0, end=1.8, text="in"),
        SubtitleWord(start=1.8, end=2.8, text="words")])])
    style = st.PRESETS["bold_pop"]
    ass = tmp_path / "s.ass"
    ass.write_text(st.to_ass(track, style, 1080, 1920))
    plain, subbed = tmp_path / "plain.mp4", tmp_path / "subbed.mp4"
    common = dict(end=4.0, encoder="libx264", source_has_audio=False)
    rd.render(_spec(media["static"], plain, **common))
    rd.render(_spec(media["static"], subbed, ass_path=str(ass), fonts_dir=str(get_settings().fonts_dir), **common))
    a, b = _frame_gray(plain, 1.5).astype(np.int16), _frame_gray(subbed, 1.5).astype(np.int16)
    y = round(style.position_y * 1920)
    band = np.abs(a[y - 60:y + 60] - b[y - 60:y + 60]).mean()
    outside = np.abs(a[:700] - b[:700]).mean()
    assert band > 15, band
    assert outside < 2, outside
    # after the cue ends there is no text anymore
    a2, b2 = _frame_gray(plain, 2.93).astype(np.int16), _frame_gray(subbed, 2.93).astype(np.int16)
    assert np.abs(a2[y - 60:y + 60] - b2[y - 60:y + 60]).mean() < 2


def test_crop_position_matches_shared_geometry(media: dict[str, Path], tmp_path: Path) -> None:
    """The rendered pixels at clip time t are the crop computed by crop_at() (what the frontend previews)."""
    plan = ReframePlan(method=ReframeMethod.MANUAL, zoom=1.1,
                       keyframes=[CropKeyframe(t=0.5, x=0.15, y=0.4), CropKeyframe(t=3.5, x=0.85, y=0.6)])
    out = tmp_path / "manual.mp4"
    rd.render(_spec(media["static"], out, start=0.0, end=5.0, encoder="libx264", source_has_audio=False,
                    reframe=plan))
    still = cv2.imread(str(media["still"]), cv2.IMREAD_GRAYSCALE)
    size = (270, 480)

    def expected(t: float, dx: int = 0) -> np.ndarray:
        c = rf.crop_at(plan, 1280, 720, 9, 16, t)
        x = min(max(c.x + dx, 0), 1280 - c.w)
        return cv2.resize(still[c.y:c.y + c.h, x:x + c.w], size, interpolation=cv2.INTER_AREA).astype(np.int16)

    for k in (0, 30, 45, 60, 90, 120):  # before, during and after the move
        t = k / 30
        got = _frame_gray(out, t, size).astype(np.int16)
        err = min(np.abs(got - expected(t + d / 30)).mean() for d in (-1, 0, 1))
        shifted = np.abs(got - expected(t, dx=24)).mean()
        assert err < 6, (t, err)
        assert shifted > 2 * err, (t, err, shifted)


def test_silence_removal_shortens(media: dict[str, Path], tmp_path: Path) -> None:
    keep = rd.keep_segments_from_silences([SilenceInterval(start=2.0, end=4.0)], 0.0, 6.0, 0.6)
    assert keep is not None
    out = tmp_path / "cut.mp4"
    spec = _spec(media["gapped"], out, start=0.0, end=6.0, keep_segments=keep)
    rd.render(spec)
    expected = rd.output_duration(spec)
    assert expected < 6.0 - 1.5
    _check(out, expected)


def test_source_without_audio_gets_aac(media: dict[str, Path], tmp_path: Path) -> None:
    out = tmp_path / "silent.mp4"
    rd.render(_spec(media["static"], out, start=0.0, end=3.0, source_has_audio=False))
    _check(out, 3.0)


def test_cancel_render(media: dict[str, Path], tmp_path: Path) -> None:
    tok = CancelToken()
    tok.cancel()
    with pytest.raises(Exception) as ei:
        rd.render(_spec(media["av"], tmp_path / "x.mp4"), tok)
    assert getattr(ei.value, "code", None) == "cancelled"
    assert not (tmp_path / "x.mp4").exists()


def test_bad_source_raises_ffmpeg_failed(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.mp4"
    bogus.write_bytes(b"not a video")
    with pytest.raises(Exception) as ei:
        rd.render(_spec(bogus, tmp_path / "y.mp4", encoder="libx264"))
    assert getattr(ei.value, "code", None) == "ffmpeg_failed"
    assert not (tmp_path / "y.mp4").exists()


@pytest.mark.skipif(not TEARS.is_file(), reason="test-media/tears_of_steel_720p.mov not available")
def test_tears_of_steel_20s_bold_pop(tmp_path: Path) -> None:
    probe = subprocess.run([get_settings().ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,r_frame_rate", "-of", "csv=p=0", str(TEARS)],
                           check=True, capture_output=True, text=True).stdout.strip().split(",")
    w, h = int(probe[0]), int(probe[1])
    num, den = probe[2].split("/")
    fps = float(num) / float(den)
    lines = ["You're not even listening", "I am listening", "We can't go back", "Not after what happened",
             "This is our last chance", "Then let's do it right"]
    cues = []
    for i, text in enumerate(lines):
        s0 = 0.5 + i * 3.2
        ws = text.split()
        step = 2.6 / len(ws)
        cues.append(SubtitleCue(id=i + 1, start=s0, end=s0 + 2.6, text=text, words=[
            SubtitleWord(start=round(s0 + j * step, 3), end=round(s0 + (j + 1) * step, 3), text=wd)
            for j, wd in enumerate(ws)]))
    track = SubtitleTrack(language="en", cues=cues)
    ass = tmp_path / "tears.ass"
    ass.write_text(st.to_ass(track, st.PRESETS["bold_pop"], 1080, 1920))
    out = tmp_path / "tears_20s.mp4"
    spec = RenderSpec(source_path=str(TEARS), source_width=w, source_height=h, source_fps=fps,
                      source_has_audio=True, start=95.0, end=115.0, output_path=str(out), out_width=1080,
                      out_height=1920, fps=min(fps, 60), reframe=ReframePlan(method=ReframeMethod.CENTER),
                      ass_path=str(ass), fonts_dir=str(get_settings().fonts_dir), encoder=rd.choose_encoder())
    t0 = time.monotonic()
    rd.render(spec)
    elapsed = time.monotonic() - t0
    info = _check(out, 20.0)
    print(f"\n[tears_of_steel] 20 s @1080x1920 bold_pop encoder={spec.encoder} render_time={elapsed:.2f}s "
          f"size={info.size / 1e6:.1f}MB")
    rd.make_thumbnail(out, tmp_path / "tears.jpg", 2.0)
