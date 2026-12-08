"""v2 render command construction: segments on the output frame grid, transitions, zooms, watermark, bumpers
(no FFmpeg execution except the cached capability probes)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.schemas.common import ReframeMethod
from app.schemas.composition import Bumper, ClipSegment, Transition, Watermark, ZoomEvent
from app.schemas.editing import CropKeyframe, ReframePlan, RenderSegment, RenderSpec, RenderZoom
from app.services import rendering as rd


def _spec(**kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path="/src/video.mp4", source_width=1920, source_height=1080, source_fps=24,
        source_has_audio=True, start=0, end=60, output_path="/out/clip.mp4", out_width=1080,
        out_height=1920, fps=30, reframe=ReframePlan(method=ReframeMethod.CENTER), encoder="h264_videotoolbox",
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


def _fc(spec: RenderSpec) -> str:
    args = rd.build_render_args(spec)
    return args[args.index("-filter_complex") + 1]


SEGS = [RenderSegment(start=10, end=12.01), RenderSegment(start=14, end=15.333, transition_in="fade_black",
                                                           transition_duration=0.4),
        RenderSegment(start=40, end=43, transition_in="zoom_punch"), RenderSegment(start=5, end=6.5)]


def test_plan_frame_grid_never_drifts() -> None:
    plan = rd.plan_render(_spec(segments=SEGS))
    assert plan.mode == "segments"
    # cut i at frame round(o_i * fps): offsets 0, 2.01, 3.343, 6.343 → frames 0, 60, 100, 190; total 7.843 → 235
    assert [s.frame_start for s in plan.segments] == [0, 60, 100, 190]
    assert [s.frames for s in plan.segments] == [60, 40, 90, 45]
    assert plan.main_duration == pytest.approx(235 / 30)
    assert abs(plan.main_duration - 7.843) <= 0.5 / 30
    assert sum(s.samples for s in plan.segments) == round(235 / 30 * 48000)
    assert [s.transition for s in plan.segments] == ["none", "fade_black", "zoom_punch", "none"]
    # inputs: 10–12 and 14–15.3 are ordered and close → one input; 40 and 5 → separate inputs
    assert [s.group for s in plan.segments] == [0, 0, 1, 2]
    assert plan.groups[0][0] == 10 and plan.groups[0][1] == pytest.approx(15.333 - 10 + rd.INPUT_MARGIN_S, abs=0.05)
    assert rd.output_duration(_spec(segments=SEGS)) == pytest.approx(235 / 30)


def test_transition_clamped_and_first_ignored() -> None:
    segs = [RenderSegment(start=0, end=2, transition_in="glitch"),
            RenderSegment(start=3, end=3.25, transition_in="blur", transition_duration=1.5),
            RenderSegment(start=5, end=7, transition_in="unknown")]
    plan = rd.plan_render(_spec(segments=segs))
    assert plan.segments[0].transition == "none"
    assert plan.segments[1].transition == "blur"
    assert plan.segments[1].transition_duration == pytest.approx(8 / 30)  # = the 8-frame segment (shortest)
    assert plan.segments[2].transition == "none"


def test_segments_graph() -> None:
    fc = _fc(_spec(segments=SEGS))
    args = rd.build_render_args(_spec(segments=SEGS))
    assert args[:6] == ["-ss", "10", "-t", "5.833333", "-i", "/src/video.mp4"]
    assert args[6:12] == ["-ss", "40", "-t", "3.5", "-i", "/src/video.mp4"]
    assert "[0:v]split=2[gv0_0][gv0_1]" in fc
    assert ("[gv0_1]trim=start=4:end=5.433333,setpts=PTS-4/TB,fps=30:start_time=0,"
            "tpad=stop_mode=clone:stop_duration=0.133333,trim=end_frame=40,setpts=PTS-STARTPTS[sv1]") in fc
    # audio: exact sample count, micro-fade (10 ms = 480 samples) at the start, fade_black dip (0.2 s) at the end
    assert ("[ga0_0]atrim=start=0:end=2.1,asetpts=PTS-STARTPTS,apad=whole_len=96000,atrim=end_sample=96000,"
            "afade=t=out:start_sample=86400:nb_samples=9600[sa0]") in fc
    assert "afade=t=in:start_sample=0:nb_samples=9600,afade=t=out:start_sample=63520:nb_samples=480[sa1]" in fc
    assert "[sa3]" in fc and "afade=t=in:start_sample=0:nb_samples=480[sa3]" in fc  # last: no fade-out
    assert "[sv0][sa0][sv1][sa1][sv2][sa2][sv3][sa3]concat=n=4:v=1:a=1[vcat][acat]" in fc
    assert "[vcat]null[vin];[vin]crop=w=606:h=1080:x=657:y=0" in fc
    # fade_black at the cut into segment 1 (t = 2.0 s), zoom_punch at 100/30 s
    assert "fade=t=out:st=1.8:d=0.2:enable='between(t,1.8,2)'" in fc
    assert "fade=t=in:st=2:d=0.2:enable='between(t,2,2.2)'" in fc
    assert "perspective=" in fc and "between(t,3.333333,3.633333)" in fc
    assert fc.endswith("[acat]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    assert args[args.index("-t", args.index("-filter_complex")) + 1] == f"{235 / 30:.3f}"


def test_single_segment_no_concat_and_no_audio_source() -> None:
    fc = _fc(_spec(segments=[RenderSegment(start=3, end=8)], source_has_audio=False))
    assert "concat" not in fc
    assert "anullsrc=r=48000:cl=stereo,atrim=end_sample=240000[sa0]" in fc
    assert "[sv0]null[vin]" in fc and "loudnorm" not in fc


def test_all_transitions_filters() -> None:
    kinds = ["flash_white", "blur", "glitch", "zoom_punch", "fade_black"]
    segs = [RenderSegment(start=0, end=2)] + [
        RenderSegment(start=2 * (i + 1), end=2 * (i + 2), transition_in=k, transition_duration=0.4)
        for i, k in enumerate(kinds)]
    fc = _fc(_spec(segments=segs))
    assert len(re.findall(r"[,;]fade=t=", fc)) == 2  # fade_black: out + in around the cut
    assert ("eq=contrast='1-max(0,1-abs(t-2)/0.2)':brightness='max(0,1-abs(t-2)/0.2)/2'"
            ":saturation='1-max(0,1-abs(t-2)/0.2)':eval=frame:enable='between(t,1.8,2.2)'") in fc
    assert "color=white" not in fc  # no RGB round trip
    assert fc.count("gblur=sigma=") >= 6  # stepped blur rising to the cut and falling after it
    assert "gblur=sigma=17" in fc or "gblur=sigma=16" in fc  # ~max sigma next to the cut
    assert "chromashift=cbh=10:crh=-10" in fc
    assert "overlay=x='trunc(28*(mod(n*37+13,17)/8-1))':y=0:enable='between(t,5.8,6.2)'" in fc
    assert "perspective=" in fc and "between(t,8,8.4)" in fc


def test_zooms_in_legacy_mode_need_cfr() -> None:
    fc = _fc(_spec(start=10, end=20, zooms=[RenderZoom(start=1, end=2, scale=1.3)]))
    assert "[vr]fps=30,perspective=" in fc and "((in-1)/30)" in fc
    plain = _fc(_spec(start=10, end=20))
    assert "perspective" not in plain and "fps=" not in plain


def test_reframe_keyframes_in_output_time() -> None:
    plan = ReframePlan(method=ReframeMethod.MANUAL, keyframes=[CropKeyframe(t=0, x=0.2), CropKeyframe(t=3, x=0.8)])
    fc = _fc(_spec(segments=[RenderSegment(start=50, end=52), RenderSegment(start=20, end=22)], reframe=plan))
    assert "[vcat]null[vin];[vin]crop=w=606:h=1080:x='clip(floor((if(lt(t,0)" in fc


def test_watermark_and_image_bumpers(tmp_path: Path) -> None:
    wm = tmp_path / "logo.png"
    wm.write_bytes(b"png")
    intro = tmp_path / "intro.jpg"
    intro.write_bytes(b"jpg")
    spec = _spec(segments=[RenderSegment(start=0, end=5)], watermark_path=str(wm), watermark_position="bottom_left",
                 watermark_scale=0.2, watermark_opacity=0.5, watermark_margin=0.05, intro_path=str(intro),
                 intro_duration=1.5, outro_path=str(intro))
    args = rd.build_render_args(spec)
    fc = args[args.index("-filter_complex") + 1]
    assert ["-i", str(wm)] == args[args.index(str(wm)) - 1: args.index(str(wm)) + 1]
    assert "[1:v]scale=216:-1:flags=lanczos,format=rgba,colorchannelmixer=aa=0.5,format=yuva420p[wm]" in fc
    assert "[wm]overlay=x=54:y=H-h-54:format=yuv420:eof_action=repeat" in fc
    assert ["-loop", "1", "-framerate", "30", "-t", "2", "-i", str(intro)] == args[args.index("-loop"):
                                                                               args.index("-loop") + 8]
    assert "trim=end_frame=45" in fc and "anullsrc=r=48000:cl=stereo,atrim=end_sample=72000[introa]" in fc
    assert "trim=end_frame=60" in fc  # outro image: default 2 s
    assert "apad=whole_len=240000,atrim=end_sample=240000[amain]" in fc
    assert "[introv][introa][vmain][amain][outrov][outroa]concat=n=3:v=1:a=1[vout][aout]" in fc
    plan = rd.plan_render(spec)
    assert plan.intro_duration == 1.5 and plan.outro_duration == 2.0 and plan.total_duration == 8.5
    assert args[args.index("-t", args.index("-filter_complex")) + 1] == "8.500"
    # micro-fades at the bumper boundaries
    assert "afade=t=in:start_sample=0:nb_samples=480,afade=t=out:start_sample=239520:nb_samples=480[sa0]" in fc
    assert rd.watermark_box(spec, 300, 100) == (54, 1920 - 72 - 54, 216, 72)


def test_video_bumper_uses_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "outro.mov"
    vid.write_bytes(b"mov")
    monkeypatch.setattr(rd, "_probe_media_cached", lambda p, m, s: (False, 14.2, True))
    spec = _spec(segments=[RenderSegment(start=0, end=5)], outro_path=str(vid))
    plan = rd.plan_render(spec)
    assert plan.outro is not None and plan.outro.duration == rd.BUMPER_MAX_S and plan.outro.has_audio
    fc = _fc(spec)
    assert "[1:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000" in fc
    assert "afade=t=in:start_sample=0:nb_samples=480[outroa]" in fc
    short = _spec(segments=[RenderSegment(start=0, end=5)], outro_path=str(vid), outro_duration=3.0)
    assert rd.plan_render(short).outro_duration == 3.0


def test_validation(tmp_path: Path) -> None:
    with pytest.raises(AppError):
        rd.build_render_args(_spec(segments=[RenderSegment(start=3, end=3.01)]))
    with pytest.raises(AppError):
        rd.build_render_args(_spec(watermark_path=str(tmp_path / "missing.png")))
    with pytest.raises(AppError):
        rd.build_render_args(_spec(intro_path=str(tmp_path / "missing.mp4")))
    wm = tmp_path / "w.png"
    wm.write_bytes(b"x")
    with pytest.raises(AppError):
        rd.build_render_args(_spec(watermark_path=str(wm), watermark_position="middle"))


def test_composition_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rd, "_probe_media_cached", lambda p, m, s: (False, 6.0, True))
    segs = [ClipSegment(id="a", start=1, end=2), ClipSegment(id="b", start=4, end=6,
                                                               transition_in=Transition(type="blur", duration=0.5))]
    assert rd.render_segments(segs) == [RenderSegment(start=1, end=2), RenderSegment(
        start=4, end=6, transition_in="blur", transition_duration=0.5)]
    z = ZoomEvent(id="z", start=1, end=2, scale=1.4, x=0.1, y=0.2, ease=0.3)
    assert rd.render_zooms([z]) == [RenderZoom(start=1, end=2, scale=1.4, x=0.1, y=0.2, ease=0.3)]
    img = tmp_path / "logo.png"
    img.write_bytes(b"x")
    vid = tmp_path / "intro.mp4"
    vid.write_bytes(b"x")
    fields = rd.brand_fields(Watermark(asset_id="w", position="center", scale=0.3), Bumper(asset_id="v", duration=4),
                             Bumper(asset_id="w", duration=3), {"w": img, "v": vid})
    assert fields["watermark_path"] == str(img) and fields["watermark_position"] == "center"
    assert fields["intro_path"] == str(vid) and fields["intro_duration"] is None  # videos keep their length
    assert fields["outro_duration"] == 3
    with pytest.raises(AppError):
        rd.brand_fields(Watermark(asset_id="missing"), None, None, {})


def test_spec_hash_tracks_assets_and_segments(tmp_path: Path) -> None:
    wm = tmp_path / "w.png"
    wm.write_bytes(b"one")
    a = _spec(watermark_path=str(wm))
    h1 = rd.spec_hash(a)
    wm.write_bytes(b"two!")
    assert rd.spec_hash(a) != h1
    seg = _spec(segments=[RenderSegment(start=0, end=5)])
    assert rd.spec_hash(seg) != rd.spec_hash(seg.model_copy(update={"segments": [RenderSegment(start=0, end=4)]}))
