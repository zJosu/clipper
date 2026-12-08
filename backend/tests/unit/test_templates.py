"""Template helpers with the real reframer: multi-segment re-planning keeps output time and hard cuts."""

from __future__ import annotations

from app.schemas.analysis import InterestPoint, VisualSample, VisualSignals
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.composition import ClipSegment
from app.schemas.media import MediaInfo
from app.services.templates import output_duration, replan_reframe


def _visual(points: list[tuple[float, float, float]]) -> VisualSignals:
    """Samples every 0.2 s; ``points`` = (from_t, to_t, interest_x)."""
    samples = []
    for a, b, x in points:
        t = a
        while t < b:
            samples.append(VisualSample(t=round(t, 3), motion=0.6, sharpness=0.5, brightness=0.5, colorfulness=0.5,
                                        interest=InterestPoint(x=x, y=0.5, weight=1.0)))
            t += 0.2
    return VisualSignals(sample_rate=5, width=320, height=180, samples=samples)


INFO = MediaInfo(path="/x.mp4", duration=200, size_bytes=1, format_name="mp4", width=1920, height=1080, fps=25,
                 has_audio=True)


def test_replan_smart_multi_segment_output_time() -> None:
    segs = [ClipSegment(id="a", start=10, end=20), ClipSegment(id="b", start=100, end=108)]
    visual = _visual([(10, 20, 0.15), (100, 108, 0.85)])
    plan = replan_reframe(ReframeMethod.SMART, segs, visual, INFO, AspectRatio.VERTICAL, zoom=1.2)
    assert plan.method == ReframeMethod.SMART and plan.zoom == 1.2
    ts = [k.t for k in plan.keyframes]
    assert ts == sorted(ts) and ts[-1] <= output_duration(segs)
    before = [k for k in plan.keyframes if k.t < 10]
    after = [k for k in plan.keyframes if k.t >= 10]
    assert before and after
    assert all(k.x < 0.5 for k in before) and all(k.x > 0.5 for k in after)
    # hard cut: the framing is held until just before the boundary, then jumps
    assert before[-1].t >= 9.99 and after[0].t == 10.0


def test_replan_static_methods() -> None:
    segs = [ClipSegment(id="a", start=0, end=5), ClipSegment(id="b", start=50, end=60)]
    fit = replan_reframe(ReframeMethod.FIT, segs, None, INFO, AspectRatio.VERTICAL, zoom=1.0)
    assert fit.method == ReframeMethod.FIT and fit.keyframes == []
    center = replan_reframe(ReframeMethod.CENTER, segs, None, INFO, AspectRatio.VERTICAL, zoom=1.5)
    assert center.method == ReframeMethod.CENTER and center.zoom == 1.5
    split = replan_reframe(ReframeMethod.SPLIT, segs, None, INFO, AspectRatio.VERTICAL, zoom=1.0)
    assert split.split_top is not None and split.split_bottom is not None
