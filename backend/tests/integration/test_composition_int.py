"""v2 composition rendered for real with FFmpeg (lavfi sources + Tears of Steel): multi-segment concat on the frame
grid, transitions at the cuts, zoom parity with the shared formula, overlays, watermark, bumpers, audio continuity
and an end-to-end export."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.config import REPO_DIR, get_settings
from app.core.proc import CancelToken
from app.schemas.common import ReframeMethod
from app.schemas.composition import (
    Bumper,
    ClipSegment,
    SourceRangeMap,
    TextOverlay,
    Transition,
    Watermark,
    ZoomEvent,
)
from app.schemas.editing import (
    ExportSettings,
    ReframePlan,
    RenderSegment,
    RenderSpec,
    RenderZoom,
    SubtitleCue,
    SubtitleTrack,
    SubtitleWord,
)
from app.schemas.media import MediaInfo
from app.services import export as ex
from app.services import rendering as rd
from app.services import subtitles as st
from app.services import zoom as zm

pytestmark = pytest.mark.integration

FF = get_settings().ffmpeg_bin
TEARS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"
BAR_SPEED = 20.0  # px per second of the white bar in the time-coded source (y = 20·t)


def _ff(*args: str) -> None:
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _frames(video: Path, w: int, h: int, pix: str = "gray") -> np.ndarray:
    ch = 3 if pix == "rgb24" else 1
    out = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-i", str(video), "-vf",
                          f"scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt", pix, "-"],
                         check=True, capture_output=True).stdout
    arr = np.frombuffer(out, dtype=np.uint8)
    return arr.reshape(-1, h, w, ch) if ch == 3 else arr.reshape(-1, h, w)


def _audio(video: Path) -> np.ndarray:
    out = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar",
                          "48000", "-f", "f32le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(out, dtype=np.float32)


def _frame_count(video: Path) -> int:
    out = subprocess.run([get_settings().ffprobe_bin, "-v", "error", "-count_frames", "-select_streams", "v:0",
                          "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(video)],
                         check=True, capture_output=True, text=True).stdout
    return int(out.strip())


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("composition_media")
    # black frame, white bar at y = 20·t (source time readable on any frame)
    _ff("-f", "lavfi", "-i", "color=c=black:s=640x400:r=30:d=19[bg];color=c=white:s=640x6:r=30:d=19[bar];"
        "[bg][bar]overlay=x=0:y='20*t'",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=19",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
        "-shortest", str(d / "timecoded.mov"))
    timecoded = d / "timecoded.mov"
    pattern = d / "pattern.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=20",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=20",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(pattern))
    rng = np.random.default_rng(7)
    tex = cv2.GaussianBlur((rng.random((720, 1280)) * 255).astype(np.float32), (0, 0), 3.0)
    tex = cv2.normalize(tex, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    cv2.imwrite(str(d / "texture.png"), tex)
    texture = d / "texture.mp4"
    _ff("-loop", "1", "-framerate", "30", "-t", "6", "-i", str(d / "texture.png"), "-c:v", "libx264", "-preset",
        "ultrafast", "-crf", "1", "-pix_fmt", "yuv420p", str(texture))
    black = d / "black.mp4"
    _ff("-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30:d=6", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", str(black))
    logo = np.zeros((100, 300, 4), np.uint8)
    logo[:, :] = (0, 255, 0, 255)  # opaque pure green (BGRA)
    cv2.imwrite(str(d / "logo.png"), logo)
    red = np.zeros((600, 800, 3), np.uint8)
    red[:, :] = (0, 0, 255)
    cv2.imwrite(str(d / "intro.png"), red)
    outro = d / "outro.mp4"  # 4:3 video with a 1 kHz tone → padded to the vertical frame
    _ff("-f", "lavfi", "-i", "color=c=blue:s=640x480:r=25:d=2.5",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=2.5",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(outro))
    return {"timecoded": timecoded, "pattern": pattern, "texture": texture, "black": black,
            "logo": d / "logo.png", "intro": d / "intro.png", "outro": outro, "dir": d}


def _spec(src: Path, out: Path, **kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path=str(src), source_width=1280, source_height=720, source_fps=30, source_has_audio=True,
        start=0, end=1, output_path=str(out), out_width=540, out_height=960, fps=30,
        reframe=ReframePlan(method=ReframeMethod.CENTER), encoder="libx264", normalize_audio=False,
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- concat on the frame grid
def test_segments_concat_exact_and_in_order(media: dict[str, Path], tmp_path: Path) -> None:
    segs = [RenderSegment(start=2, end=4.5), RenderSegment(start=12, end=14.31),  # ordered, same input
            RenderSegment(start=8, end=9.15), RenderSegment(start=8.5, end=10.0)]  # reordered + duplicated range
    out = tmp_path / "concat.mp4"
    spec = _spec(media["timecoded"], out, source_width=640, source_height=400, segments=segs)
    progress: list[float] = []
    rd.render(spec, CancelToken(), lambda f, _m: progress.append(f))
    plan = rd.plan_render(spec)
    total_frames = sum(s.frames for s in plan.segments)
    assert total_frames == round(sum(s.end - s.start for s in segs) * 30)
    assert _frame_count(out) == total_frames  # exact frame count (±0)
    info = rd.probe_output(out)
    assert abs(info.duration - total_frames / 30) <= 1 / 30 + 1e-3
    assert progress[-1] == 1.0

    frames = _frames(out, 270, 480)
    assert len(frames) == total_frames

    def src_time(n: int) -> float:
        col = frames[n][:, 135].astype(int)
        rows = np.where(col > 128)[0]
        assert len(rows), f"bar not found on frame {n}"
        return float(rows[0]) * (400 / 480) / BAR_SPEED

    for seg in plan.segments:
        for k in (1, seg.frames // 2, seg.frames - 2):
            n = seg.frame_start + k
            expected = seg.src_start + k / 30
            assert abs(src_time(n) - expected) <= 0.07, (seg.index, k, src_time(n), expected)


def test_audio_continuity_no_clicks(media: dict[str, Path], tmp_path: Path) -> None:
    segs = [RenderSegment(start=1.013, end=2.5), RenderSegment(start=6.3, end=7.7),
            RenderSegment(start=3.111, end=4.6), RenderSegment(start=10.0013, end=11)]  # 440 Hz phase jumps
    out = tmp_path / "clicks.mp4"
    spec = _spec(media["timecoded"], out, source_width=640, source_height=400, segments=segs)
    rd.render(spec)
    plan = rd.plan_render(spec)
    pcm = _audio(out)
    steady = np.abs(np.diff(pcm[int(0.3 * 48000): int(1.2 * 48000)])).max()  # sine slope (no cut)
    assert steady > 0.005  # lavfi sine: amplitude 1/8 → max slope ≈ 0.0072 per sample
    for seg in plan.segments[1:]:
        c = seg.sample_start
        window = np.abs(np.diff(pcm[c - 960: c + 960]))
        assert window.max() <= steady * 1.35, (seg.index, float(window.max()), float(steady))

    # sanity: the same cut without micro-fades produces a click this metric detects
    naive = tmp_path / "naive.wav"
    _ff("-ss", "1.013", "-t", "1.487", "-i", str(media["timecoded"]), "-ss", "3.111", "-t", "1.4", "-i",
        str(media["timecoded"]), "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[a]", "-map", "[a]",
        "-ac", "1", "-ar", "48000", str(naive))
    raw = np.frombuffer(subprocess.run([FF, "-loglevel", "error", "-i", str(naive), "-f", "f32le", "-"],
                                       check=True, capture_output=True).stdout, dtype=np.float32)
    c = round(1.487 * 48000)
    assert np.abs(np.diff(raw[c - 960: c + 960])).max() > steady * 2


# --------------------------------------------------------------------------- transitions
def _cut_frames(plan: rd.RenderPlan) -> list[int]:
    return [s.frame_start for s in plan.segments[1:]]


def test_each_transition_visible_at_the_cut(media: dict[str, Path], tmp_path: Path) -> None:
    kinds = ["fade_black", "flash_white", "blur", "glitch", "zoom_punch"]
    segs = [RenderSegment(start=0, end=2)] + [
        RenderSegment(start=2 + 3 * i, end=4 + 3 * i, transition_in=k, transition_duration=0.6)
        for i, k in enumerate(kinds)]
    ref_spec = _spec(media["pattern"], tmp_path / "ref.mp4",
                     segments=[s.model_copy(update={"transition_in": "none"}) for s in segs])
    fx_spec = _spec(media["pattern"], tmp_path / "fx.mp4", segments=segs)
    rd.render(ref_spec)
    rd.render(fx_spec)
    plan = rd.plan_render(fx_spec)
    ref = _frames(tmp_path / "ref.mp4", 270, 480)
    fx = _frames(tmp_path / "fx.mp4", 270, 480)
    assert len(ref) == len(fx) == sum(s.frames for s in plan.segments)
    cuts = dict(zip(kinds, _cut_frames(plan), strict=True))

    def diff(n: int) -> float:
        return float(np.abs(fx[n].astype(int) - ref[n].astype(int)).mean())

    def lap_var(img: np.ndarray) -> float:
        return float(cv2.Laplacian(img, cv2.CV_64F).var())

    # outside every transition window the frames are untouched
    for c in cuts.values():
        assert diff(c - 20) < 1.5 and diff(c + 25) < 1.5
    c = cuts["fade_black"]
    assert fx[c].mean() < 20 and fx[c - 1].mean() < ref[c - 1].mean() * 0.4
    assert fx[c - 9].mean() > ref[c - 9].mean() * 0.85  # the dip starts 0.3 s before the cut
    c = cuts["flash_white"]
    assert fx[c].mean() > 230 and fx[c + 4].mean() > ref[c + 4].mean() + 30
    c = cuts["blur"]
    assert lap_var(fx[c]) < 0.25 * lap_var(ref[c])
    assert lap_var(fx[c - 7]) < 0.5 * lap_var(ref[c - 7]) and lap_var(fx[c + 25]) > 0.7 * lap_var(ref[c + 25])
    c = cuts["glitch"]  # chroma split (invisible in luma) + per-frame horizontal jitter of up to 28 px
    window = [diff(n) for n in range(c - 8, c + 9)]
    assert max(window) > 4 and sum(d > 1.0 for d in window) >= 0.6 * len(window)
    c = cuts["zoom_punch"]
    expected = cv2.warpAffine(ref[c].astype(np.float32), np.array(
        [[1 / 1.15, 0, 0.5 * 270 * (1 - 1 / 1.15)], [0, 1 / 1.15, 0.5 * 480 * (1 - 1 / 1.15)]]), (270, 480),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    zoom_err = float(np.abs(expected[30:-30, 30:-30] - fx[c][30:-30, 30:-30]).mean())
    assert zoom_err < 0.4 * diff(c) and zoom_err < 12


# --------------------------------------------------------------------------- zoom parity
def test_zoom_matches_formula_without_jitter(media: dict[str, Path], tmp_path: Path) -> None:
    zooms = [RenderZoom(start=0.5, end=2.5, scale=1.6, x=0.3, y=0.65, ease=0.6),
             RenderZoom(start=3.0, end=4.5, scale=1.25, x=0.8, y=0.2, ease=0.3)]
    seg = [RenderSegment(start=0.5, end=5.5)]
    rd.render(_spec(media["texture"], tmp_path / "plain.mp4", segments=seg, source_has_audio=False))
    rd.render(_spec(media["texture"], tmp_path / "zoom.mp4", segments=seg, zooms=zooms, source_has_audio=False))
    w, h = 540, 960
    plain = _frames(tmp_path / "plain.mp4", w, h)[10].astype(np.float32)  # static source → one reference
    zoomed = _frames(tmp_path / "zoom.mp4", w, h)

    def expected(t: float, dx: float = 0.0) -> np.ndarray:
        win = zm.visible_window(t, zooms, w, h)
        s = win.w / w
        m = np.array([[s, 0, win.x + dx], [0, s, win.y]], dtype=np.float64)
        return cv2.warpAffine(plain, m, (w, h), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_REPLICATE)

    errs, shifted = [], []
    for n in range(len(zoomed)):
        t = n / 30
        frame = zoomed[n].astype(np.float32)[40:-40, 40:-40]
        errs.append(float(np.abs(expected(t)[40:-40, 40:-40] - frame).mean()))
        if zm.zoom_at(t, zooms).z > 1.05:
            shifted.append(float(np.abs(expected(t, 1.0)[40:-40, 40:-40] - frame).mean()) - errs[-1])
    assert max(errs) < 1.6, max(errs)  # every frame (ramps included) matches the formula
    # a 1 px error of the window would be clearly measurable on every zoomed frame → the render follows the
    # formula with sub-pixel accuracy (no integer crop jitter)
    assert shifted and min(shifted) > 0.3


# --------------------------------------------------------------------------- overlays / watermark / bumpers
def test_overlay_text_drawn_in_expected_box(media: dict[str, Path], tmp_path: Path) -> None:
    style = st.OVERLAY_PRESETS["hook_bold"].model_copy(update={"shadow_depth": 0.0, "outline_width": 0.0})
    hook = TextOverlay(id="h", kind="hook", text="Wait for the *ending*", start=0, end=2.5, x=0.5, y=0.3,
                       style=style, animation="none")
    typer = TextOverlay(id="t", text="Typing out this text", start=2.5, end=4.5, x=0.5, y=0.7,
                        style=style, animation="typewriter")
    ass = tmp_path / "ov.ass"
    ass.write_text(st.to_ass(None, st.PRESETS["bold_pop"], [hook, typer], 1080, 1920))
    out = tmp_path / "ov.mp4"
    rd.render(_spec(media["black"], out, out_width=1080, out_height=1920, segments=[RenderSegment(start=0, end=5)],
                    ass_path=str(ass), source_has_audio=False))
    rgb = _frames(out, 1080, 1920, "rgb24")
    frame = rgb[30].astype(int)
    lum = frame.mean(axis=2)
    ys, xs = np.where(lum > 100)
    lay = st.layout_overlay(hook.text, style, 1080)
    cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    assert abs(cx - 540) < 12 and abs(cy - 0.3 * 1920) < 0.6 * lay.font_size
    measured_w = xs.max() - xs.min()
    assert abs(measured_w - lay.block_width) / lay.block_width < 0.1  # wrap metric within 10 %
    accent = (frame[:, :, 0] > 180) & (frame[:, :, 1] > 150) & (frame[:, :, 2] < 90)  # #FACC15 yellow
    _, ax = np.where(accent)
    assert len(ax) > 500 and ax.min() > cx  # the accented last word is on the right half
    # typewriter: characters appear progressively
    lit = [int((rgb[n].mean(axis=2) > 100)[1100:1600].sum()) for n in (76, 82, 88, 110)]
    assert lit[0] < lit[1] < lit[2] <= lit[3] and lit[0] < 0.5 * lit[3]


def test_watermark_at_position(media: dict[str, Path], tmp_path: Path) -> None:
    out = tmp_path / "wm.mp4"
    spec = _spec(media["black"], out, out_width=1080, out_height=1920, segments=[RenderSegment(start=0, end=2)],
                 source_has_audio=False, watermark_path=str(media["logo"]), watermark_position="bottom_right", watermark_scale=0.25,
                 watermark_opacity=1.0, watermark_margin=0.05)
    rd.render(spec)
    frame = _frames(out, 1080, 1920, "rgb24")[20].astype(int)
    green = (frame[:, :, 1] > 150) & (frame[:, :, 0] < 90) & (frame[:, :, 2] < 90)
    ys, xs = np.where(green)
    x, y, w, h = rd.watermark_box(spec, 300, 100)
    assert abs(xs.min() - x) <= 2 and abs(xs.max() + 1 - (x + w)) <= 2
    assert abs(ys.min() - y) <= 2 and abs(ys.max() + 1 - (y + h)) <= 2
    half = tmp_path / "wm_half.mp4"
    rd.render(spec.model_copy(update={"output_path": str(half), "watermark_opacity": 0.5}))
    g = _frames(half, 1080, 1920, "rgb24")[20].astype(int)[y + 10: y + h - 10, x + 10: x + w - 10, 1].mean()
    assert 100 < g < 160  # ~half of the opaque green level


def test_intro_outro_durations_and_audio(media: dict[str, Path], tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    durations: list[float | None] = []
    real_run = rd.run_ffmpeg

    def spy(args: list[str], **kw: object) -> None:
        durations.append(kw.get("duration"))  # type: ignore[arg-type]
        real_run(args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(rd, "run_ffmpeg", spy)
    out = tmp_path / "bumpers.mp4"
    spec = _spec(media["timecoded"], out, source_width=640, source_height=400,
                 segments=[RenderSegment(start=1, end=3), RenderSegment(start=5, end=6)],
                 intro_path=str(media["intro"]), intro_duration=1.5, outro_path=str(media["outro"]))
    progress: list[float] = []
    rd.render(spec, CancelToken(), lambda f, _m: progress.append(f))
    plan = rd.plan_render(spec)
    assert plan.intro_duration == 1.5 and plan.outro_duration == pytest.approx(2.5)
    assert _frame_count(out) == 45 + 90 + 75
    assert abs(rd.probe_output(out).duration - 7.0) <= 0.05
    rgb = _frames(out, 270, 480, "rgb24").astype(int)
    intro = rgb[20]
    assert intro[240, 135, 0] > 200 and intro[240, 135, 1] < 60  # red image, letterboxed (4:3 → 9:16)
    assert intro[10, 135].max() < 30  # black padding above
    outro = rgb[-20]
    assert outro[240, 135, 2] > 150 and outro[10, 135].max() < 30  # blue video padded with black
    pcm = _audio(out)
    intro_rms = float(np.sqrt(np.mean(pcm[: int(1.4 * 48000)] ** 2)))
    main_rms = float(np.sqrt(np.mean(pcm[int(1.7 * 48000): int(4.3 * 48000)] ** 2)))
    outro_rms = float(np.sqrt(np.mean(pcm[int(4.7 * 48000): int(6.8 * 48000)] ** 2)))
    assert intro_rms < 1e-3 and main_rms > 0.05 and outro_rms > 0.05
    spectrum = np.abs(np.fft.rfft(pcm[5 * 48000: 6 * 48000]))
    assert abs(int(np.argmax(spectrum)) - 1000) <= 3  # the outro's own 1 kHz tone
    assert progress[-1] == 1.0 and durations == [pytest.approx(7.0)]  # progress measured over the whole output


# --------------------------------------------------------------------------- export end to end
def _media_info(path: Path, w: int, h: int, duration: float) -> MediaInfo:
    return MediaInfo(path=str(path), format_name="mov", duration=duration, width=w, height=h, fps=30,
                     video_codec="h264", audio_codec="pcm_s16le", has_audio=True, size_bytes=path.stat().st_size)


def test_export_clip_with_composition(media: dict[str, Path], tmp_path: Path) -> None:
    track = SubtitleTrack(language="en", cues=[
        SubtitleCue(id=1, start=0.2, end=1.2, text="first words", words=[
            SubtitleWord(start=0.2, end=0.6, text="first"), SubtitleWord(start=0.7, end=1.2, text="words")]),
        SubtitleCue(id=2, start=2.1, end=2.9, text="after cut", words=[])])
    inp = ex.ExportInput(
        clip_id="c1", title="Composed clip", start=0, end=0, source=_media_info(media["timecoded"], 640, 400, 19),
        reframe=ReframePlan(method=ReframeMethod.CENTER), subtitle_track=track,
        subtitle_style=st.PRESETS["bold_pop"], subtitles_enabled=True, volume=1.0,
        settings=ExportSettings(resolution="720p", normalize_audio=True), audio_signals=None,
        attribution_text="Test media", creator_notes="", out_dir=tmp_path / "exports", slug="composed",
        segments=[ClipSegment(id="a", start=2, end=4), ClipSegment(id="b", start=9, end=10.5,
                                                                    transition_in=Transition(type="fade_black"))],
        overlays=[TextOverlay(id="h", kind="hook", text="Hook *now*", start=0, end=2)],
        zooms=[ZoomEvent(id="z", start=2.2, end=3.2, scale=1.3)],
        watermark=Watermark(asset_id="logo"), intro=Bumper(asset_id="intro", duration=1.0),
        asset_paths={"logo": media["logo"], "intro": media["intro"]},
        source_ranges=[SourceRangeMap(work_start=0, orig_start=100, duration=5),
                       SourceRangeMap(work_start=5, orig_start=300, duration=14)],
        prefer_hw_encoder=True,
    )
    out = ex.export_clip(inp)
    assert out.intro_duration == 1.0 and out.overlays_burned == 1 and out.subtitles_burned
    assert (out.width, out.height) == (720, 1280)
    assert abs(out.duration - 4.5) <= 0.05
    srt = out.srt_path.read_text() if out.srt_path else ""
    assert "00:00:01,200 --> 00:00:02,200" in srt  # sidecar in the exported file's time (after the intro)
    assert "Dialogue: 1,0:00:01.20" in (out.ass_path.read_text() if out.ass_path else "")
    assert not list((tmp_path / "exports").glob(".*burn.ass"))
    meta = json.loads(out.metadata_path.read_text())
    assert meta["format_version"] == 2
    assert [s["original"] for s in meta["segments"]] == [[[102.0, 104.0]], [[304.0, 305.5]]]
    assert meta["segments"][1]["output_start"] == 2.0 and meta["segments"][1]["transition_in"]["type"] == "fade_black"
    assert meta["overlays"][0]["text"] == "Hook *now*" and meta["zooms"][0]["scale"] == 1.3
    assert meta["brand"]["watermark"]["asset_id"] == "logo" and meta["output"]["intro_duration"] == 1.0
    assert meta["timestamps"]["original_start"] == 102.0 and meta["subtitles"]["sidecar_offset"] == 1.0


# --------------------------------------------------------------------------- performance (real media)
@pytest.mark.skipif(not TEARS.exists(), reason="test media not downloaded")
def test_performance_45s_full_composition_videotoolbox(tmp_path: Path, media: dict[str, Path]) -> None:
    if not rd.encoder_works("h264_videotoolbox"):
        pytest.skip("VideoToolbox not available")
    segs = [RenderSegment(start=60, end=72), RenderSegment(start=95, end=107, transition_in="fade_black"),
            RenderSegment(start=130, end=141, transition_in="zoom_punch"),
            RenderSegment(start=200, end=210, transition_in="flash_white")]
    words = [SubtitleWord(start=0.2 + i * 0.4, end=0.5 + i * 0.4, text=f"word{i}") for i in range(110)]
    cues = [SubtitleCue(id=i + 1, start=words[3 * i].start, end=words[3 * i + 2].end,
                        text=" ".join(w.text for w in words[3 * i: 3 * i + 3]), words=words[3 * i: 3 * i + 3])
            for i in range(36)]
    hook = TextOverlay(id="h", kind="hook", text="The moment *everything* changed", start=0, end=3,
                       animation="pop")
    ass = tmp_path / "perf.ass"
    ass.write_text(st.to_ass(SubtitleTrack(cues=cues), st.PRESETS["bold_pop"], [hook], 1080, 1920))
    spec = RenderSpec(
        source_path=str(TEARS), source_width=1280, source_height=534, source_fps=24, source_has_audio=True,
        start=0, end=1, output_path=str(tmp_path / "perf.mp4"), out_width=1080, out_height=1920, fps=24,
        reframe=ReframePlan(method=ReframeMethod.CENTER), segments=segs,
        zooms=[RenderZoom(start=5, end=7.5, scale=1.3, x=0.4, y=0.4), RenderZoom(start=30, end=32, scale=1.2)],
        ass_path=str(ass), watermark_path=str(media["logo"]), intro_path=str(media["intro"]), intro_duration=2.0,
        encoder="h264_videotoolbox", normalize_audio=True,
    )
    t0 = time.monotonic()
    rd.render(spec)
    elapsed = time.monotonic() - t0
    info = rd.probe_output(Path(spec.output_path))
    print(f"\n[perf] 45 s 1080x1920 composition (4 segments, 2 zooms, 3 transitions, hook + subtitles, "
          f"watermark, 2 s intro) rendered in {elapsed:.2f} s with VideoToolbox")
    assert abs(info.duration - 47.0) <= 0.1
    assert elapsed < 25
