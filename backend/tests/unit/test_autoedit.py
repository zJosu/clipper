"""AI automations: hook texts (FakeLLM), zoom suggestions (invariants) and the output-frame center mapping."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.schemas.analysis import (
    AnalysisResult,
    AudioSignals,
    ClipCandidate,
    InterestPoint,
    VisualSample,
    VisualSignals,
    Word,
)
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.composition import ClipSegment, OverlayStyle
from app.schemas.editing import CropKeyframe, ReframePlan, SplitRegion
from app.services import autoedit, reframing
from app.services.autoedit import (
    CUT_MARGIN_S,
    MIN_GAP_S,
    HookInput,
    OutputTimeline,
    clean_hook,
    count_words,
    generate_hooks,
    map_interest_to_output,
    shorten_title,
    suggest_hook,
    suggest_zooms,
)


class FakeLLM:
    def __init__(self, reply: dict[str, Any] | None = None, error: AppError | None = None) -> None:
        self.reply = reply or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], **kw: Any
                        ) -> dict[str, Any]:
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema, **kw})
        if self.error:
            raise self.error
        return self.reply


CLIPS = [
    HookInput("c-a", "Rockstar confirms GTA VI release date — full trailer breakdown", "The release is in 2026!",
              "They finally confirmed the date.", "news"),
    HookInput("c-b", "Thom and Celia argue on the bridge", "You never cared about me.", None, "drama"),
]


# --------------------------------------------------------------------------- text helpers
def test_clean_hook_rules() -> None:
    assert clean_hook('"This changes *everything* forever." 🚀🔥 #gaming') == "This changes *everything* forever"
    assert count_words(clean_hook("one two three four five six seven eight nine ten")) == 8
    # only one accent span kept, extra / unbalanced asterisks removed
    assert clean_hook("*Never* trust *this* robot") == "*Never* trust this robot"
    assert clean_hook("a *b") == "a b"
    # accent spanning too many words is dropped
    assert clean_hook("*this is way too long* ok") == "this is way too long ok"
    assert clean_hook("¿Por qué *nadie* lo vio venir?") == "¿Por qué *nadie* lo vio venir?"
    assert clean_hook("🔥🔥") == ""
    # truncation keeps the accent balanced
    out = clean_hook("w1 w2 w3 w4 w5 w6 w7 *w8 w9* w10")
    assert count_words(out) == 8 and out.count("*") % 2 == 0
    # too long: keep whole leading clauses, or truncate without a dangling function word
    assert clean_hook("GTA VI ya tiene fecha: saldrá el 26 de mayo de 2026") == "GTA VI ya tiene fecha"
    assert clean_hook("This is what happens when you open the box right now") == \
        "This is what happens when you open"


def test_shorten_title() -> None:
    assert shorten_title("Rockstar confirms GTA VI release date — full trailer breakdown") == \
        "Rockstar confirms GTA VI release date"
    assert shorten_title("Highlight at 03:21 🎬") == "Highlight at"
    assert count_words(shorten_title(" ".join(f"w{i}" for i in range(20)))) == 8
    assert shorten_title("Hello world.") == "Hello world"


# --------------------------------------------------------------------------- hooks
async def test_generate_hooks_single_request_prompt_and_validation() -> None:
    llm = FakeLLM({"hooks": [
        {"id": "C1", "text": "¡GTA VI ya tiene *fecha*! 🎮 #gta"},
        {"id": "c2", "text": "Una pelea que lo cambia todo, de verdad, sin exagerar nada más"},
    ]})
    out = await generate_hooks(CLIPS, "es", llm, "qwen3.5:9b")
    assert len(llm.calls) == 1  # ONE request for every clip
    call = llm.calls[0]
    assert "Spanish" in call["user"] and "[C1]" in call["user"] and "[C2]" in call["user"]
    assert "GTA VI" in call["user"] and "They finally confirmed the date." in call["user"]
    assert "8 words" in call["system"] and "honest" in call["system"]
    assert call["schema"]["properties"]["hooks"]["items"]["properties"]["id"]["enum"] == ["C1", "C2"]
    assert call["schema"]["properties"]["hooks"]["minItems"] == 2
    assert out["c-a"] == "¡GTA VI ya tiene *fecha*!"
    assert count_words(out["c-b"]) == 8 and "#" not in out["c-b"]


async def test_generate_hooks_fallbacks() -> None:
    # no LLM → shortened titles
    out = await generate_hooks(CLIPS, "en", None, None)
    assert out == {"c-a": "Rockstar confirms GTA VI release date", "c-b": "Thom and Celia argue on the bridge"}
    # missing / empty answers fall back per clip
    llm = FakeLLM({"hooks": [{"id": "C2", "text": "🔥"}, {"id": "C9", "text": "bogus"}]})
    out = await generate_hooks(CLIPS, None, llm, "m")
    assert out["c-a"] == "Rockstar confirms GTA VI release date" and out["c-b"] == "Thom and Celia argue on the bridge"
    assert "language of that clip" in llm.calls[0]["user"]
    # LLM errors → fallback (or raise when asked); cancellation always propagates
    err = AppError(ErrorCode.LLM_BAD_RESPONSE, "bad", recoverable=True)
    assert (await generate_hooks(CLIPS, "en", FakeLLM(error=err), "m"))["c-b"] == "Thom and Celia argue on the bridge"
    with pytest.raises(AppError):
        await generate_hooks(CLIPS, "en", FakeLLM(error=err), "m", fallback_on_error=False)
    with pytest.raises(AppError) as exc:
        await generate_hooks(CLIPS, "en", FakeLLM(error=AppError(ErrorCode.CANCELLED, "c")), "m")
    assert exc.value.code == ErrorCode.CANCELLED
    # plain tuples are accepted
    assert await generate_hooks([("x", "A title here", "", None, "general")], None, None, None) == {"x": "A title here"}


async def test_suggest_hook() -> None:
    llm = FakeLLM({"text": "GTA VI has a *date*", "alternatives": [
        "When is GTA VI out?", "gta vi has a date", "Rockstar finally *confirms* it", "Extra one"]})
    s = await suggest_hook(CLIPS[0], "en", llm, "m")
    assert s.text == "GTA VI has a *date*"
    assert s.alternatives == ["When is GTA VI out?", "Rockstar finally *confirms* it", "Extra one"]
    assert "English" in llm.calls[0]["user"]
    assert llm.calls[0]["schema"]["properties"]["alternatives"]["minItems"] == 3
    # without LLM: title + real lines of the clip only
    s = await suggest_hook(CLIPS[0], "en", None, None)
    assert s.text == "Rockstar confirms GTA VI release date"
    assert s.alternatives == ["They finally confirmed the date", "The release is in 2026!"]


def test_build_hook_overlay() -> None:
    style = OverlayStyle(preset="hook_box", box_color="#000000")
    ov = autoedit.build_hook_overlay("Hello *world*", clip_duration=2.0, duration=3.0, style=style,
                                     animation="fade", origin="template")
    assert ov.kind == "hook" and ov.start == 0 and ov.end == 2.0 and ov.style.preset == "hook_box"
    assert ov.origin == "template" and ov.animation == "fade"


# --------------------------------------------------------------------------- zooms
def _words(spec: list[tuple[float, str]]) -> list[Word]:
    return [Word(start=t, end=t + 0.3, text=f" {w}") for t, w in spec]


def _audio(duration: float, loud: list[float], base: float = -30.0) -> AudioSignals:
    env = [base] * int(duration * 10)
    for t in loud:
        for k in range(int(t * 10) - 2, int(t * 10) + 3):
            if 0 <= k < len(env):
                env[k] = -8.0
    return AudioSignals(sample_rate=10, rms_db=env, mean_db=base, peak_db=-8, peaks=loud)


def _check_invariants(zooms: list[Any], tl: OutputTimeline) -> None:
    assert len(zooms) <= 3
    edges = [0.0, *tl.cuts, tl.total]
    for z in zooms:
        assert z.origin == "ai"
        assert 1.15 <= z.scale <= 1.30
        assert 1.2 - 1e-6 <= z.end - z.start <= 2.5 + 1e-6
        for c in edges:  # never within 0.5 s of a cut (nor of the clip start/end)
            assert z.end <= c - CUT_MARGIN_S + 1e-6 or z.start >= c + CUT_MARGIN_S - 1e-6, (z, c)
        assert 0 <= z.x <= 1 and 0 <= z.y <= 1
    for a, b in itertools.pairwise(zooms):
        assert b.start - a.end >= MIN_GAP_S - 1e-6


def test_suggest_zooms_uses_real_signals_and_respects_invariants() -> None:
    segs = [ClipSegment(id="s1", start=100, end=112), ClipSegment(id="s2", start=130, end=145)]
    tl = OutputTimeline.of(segs)
    words = _words([(101.0, "We"), (101.4, "won"), (101.8, "1000000"), (104, "dollars."),
                    (106.0, "Incredible!"), (111.7, "never!"),  # 111.7 is 0.3 s from the cut → shifted
                    (132.0, "This"), (132.4, "is"), (132.8, "fine."),
                    (138.0, "Stop!"), (150.0, "outside!")])
    audio = _audio(200, loud=[138.1, 120.0])  # 120 s is cut out of the clip
    zooms = suggest_zooms(segs, words, audio, None, src_w=1920, src_h=1080, max_zooms=3)
    assert zooms, "emphasis in the signals must produce zooms"
    _check_invariants(zooms, tl)
    # the strongest moment (exclamation + loudness at 138 s source → 12 + 8 = 20 s output) is used
    assert any(z.start <= 20.0 <= z.end for z in zooms)
    # nothing comes from outside the segments (150 s source is not in the clip)
    assert all(z.end <= tl.total for z in zooms)
    assert (zooms[0].x, zooms[0].y) == autoedit.DEFAULT_CENTER  # no visual signals


def test_suggest_zooms_without_emphasis_is_empty() -> None:
    segs = [ClipSegment(id="s1", start=0, end=30)]
    calm = _words([(1, "just"), (2, "some"), (3, "calm"), (4, "talking")])
    assert suggest_zooms(segs, calm, _audio(40, loud=[]), None) == []
    assert suggest_zooms([], calm, None, None) == []


def test_suggest_zooms_hook_line_and_max() -> None:
    segs = [ClipSegment(id="s1", start=0, end=60)]
    words = _words([(t, w) for t, w in [(2, "The"), (2.4, "memory"), (2.8, "box"), (3.2, "is"), (3.6, "gone.")]]
                   + [(10.0 + 6 * i, f"{i}!") for i in range(8)])
    zooms = suggest_zooms(segs, words, None, None, hook_line="The memory box is gone", max_zooms=3)
    assert len(zooms) == 3
    _check_invariants(zooms, OutputTimeline.of(segs))
    assert zooms[0].start <= 2.0 <= zooms[0].end  # the hook line (score 0.8) is chosen first
    assert suggest_zooms(segs, words, None, None, max_zooms=1)[0].scale > 1.15


def test_suggest_zooms_short_segments_never_zoom() -> None:
    # segments shorter than 2 × margin + 1.2 s cannot host a zoom away from the cuts
    segs = [ClipSegment(id=f"s{i}", start=i * 10.0, end=i * 10.0 + 2.0) for i in range(5)]
    words = _words([(i * 10.0 + 1.0, "Wow!") for i in range(5)])
    assert suggest_zooms(segs, words, None, None) == []


# --------------------------------------------------------------------------- center mapping
def test_crop_geometry_matches_reframing() -> None:
    for (w, h, aspect, zoom, cx, cy) in [(1920, 1080, AspectRatio.VERTICAL, 1.0, 0.3, 0.5),
                                         (1280, 720, AspectRatio.SQUARE, 1.4, 0.9, 0.1),
                                         (1920, 800, AspectRatio.PORTRAIT, 2.0, 0.0, 1.0)]:
        aw, ah = aspect.ratio
        plan = ReframePlan(method=ReframeMethod.MANUAL, keyframes=[CropKeyframe(t=0, x=cx, y=cy)], zoom=zoom)
        ref = reframing.crop_at(plan, w, h, aw, ah, 0.0)
        assert autoedit._crop_window(w, h, aw, ah, zoom, cx, cy) == (ref.x, ref.y, ref.w, ref.h)


def test_map_interest_to_output_methods() -> None:
    plan = ReframePlan(method=ReframeMethod.SMART, keyframes=[CropKeyframe(t=0, x=0.25, y=0.5),
                                                               CropKeyframe(t=10, x=0.75, y=0.5)])
    # crop window centered on the point at t=0 → output center
    x, y = map_interest_to_output(0.25, 0.5, plan, 1920, 1080, AspectRatio.VERTICAL, 0.0)
    assert x == pytest.approx(0.5, abs=0.01) and y == pytest.approx(0.5, abs=0.01)
    # same point when the camera moved right → left edge of the output (clamped)
    x, _ = map_interest_to_output(0.25, 0.5, plan, 1920, 1080, AspectRatio.VERTICAL, 10.0)
    assert x == 0.0
    # FIT: 16:9 letterboxed in 9:16 → x unchanged, y squeezed around the middle band
    fit = ReframePlan(method=ReframeMethod.FIT)
    x, y = map_interest_to_output(0.2, 0.0, fit, 1920, 1080, AspectRatio.VERTICAL, 0)
    assert x == pytest.approx(0.2) and y == pytest.approx(0.5 - (1080 * 1000 / 1920) / (1000 * 16 / 9) / 2)
    # SPLIT: point inside the top region lands in the top half
    split = ReframePlan(method=ReframeMethod.SPLIT, split_top=SplitRegion(x=0.7, y=0.0, w=0.3, h=0.4),
                        split_bottom=SplitRegion(x=0.0, y=0.0, w=0.7, h=1.0), split_ratio=0.4)
    _, y_top = map_interest_to_output(0.85, 0.2, split, 1920, 1080, AspectRatio.VERTICAL, 0)
    _, y_bot = map_interest_to_output(0.3, 0.5, split, 1920, 1080, AspectRatio.VERTICAL, 0)
    assert y_top < 0.4 < y_bot


def test_zoom_center_from_visual_interest() -> None:
    segs = [ClipSegment(id="s1", start=0, end=20)]
    visual = VisualSignals(sample_rate=5, width=320, height=180, samples=[
        VisualSample(t=t / 5, motion=0.5, sharpness=0.5, brightness=0.5, colorfulness=0.5,
                     interest=InterestPoint(x=0.6, y=0.3, weight=1.0)) for t in range(100)])
    plan = ReframePlan(method=ReframeMethod.SMART, keyframes=[CropKeyframe(t=0, x=0.6, y=0.5)])
    zooms = suggest_zooms(segs, _words([(5, "Unbelievable!")]), None, visual, reframe=plan, src_w=1920,
                          src_h=1080)
    assert len(zooms) == 1
    assert zooms[0].x == pytest.approx(0.5, abs=0.02) and zooms[0].y == pytest.approx(0.3, abs=0.02)


# --------------------------------------------------------------------------- analysis cache
def test_hook_line_from_analysis(tmp_path: Path) -> None:
    analysis = AnalysisResult(llm_model="m", instructions="", selection_mode="ai", candidates=[
        ClipCandidate(start=10, end=40, title="t", description="d", rationale="r", category="c", interest=50,
                      hook=50, standalone=50, hook_line="This is the line"),
        ClipCandidate(start=100, end=130, title="t", description="d", rationale="r", category="c", interest=50,
                      hook=50, standalone=50, hook_line="Other"),
    ])
    (tmp_path / "analysis.abc.json").write_text(json.dumps({"version": 1, "data": analysis.model_dump()}))
    assert autoedit.hook_line_from_analysis(tmp_path, 12, 38) == "This is the line"
    assert autoedit.hook_line_from_analysis(tmp_path, 60, 80) is None
    assert autoedit.hook_line_from_analysis(None, 0, 1) is None
