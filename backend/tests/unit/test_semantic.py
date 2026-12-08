"""Unit tests for the semantic analysis (FakeLLM test double; no network, no models)."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.common import ClipOrigin
from app.schemas.settings import GenerationSettings
from app.services.semantic import (
    CATEGORIES,
    RefIndex,
    analyze_content,
    build_window_timeline,
    clamp_title,
    fmt_ts,
    moments_schema,
    plan_windows,
    signal_candidates,
)
from tests.ai_fixtures import (
    make_audio,
    make_scenes,
    make_transcript,
    make_vision,
    make_visual,
    numbered_sentences,
)


class FakeLLM:
    """Records prompts and returns crafted JSON replies (one per call, last one repeated)."""

    def __init__(self, replies: list[Any], *, installed: bool = True) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []
        self.installed = installed

    async def ensure_model(self, model: str, token: CancelToken | None = None) -> None:
        if not self.installed:
            raise AppError(ErrorCode.MODEL_NOT_INSTALLED, f"run `ollama pull {model}`", recoverable=True)

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], **kw: Any) -> dict:
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema, **kw})
        reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        if isinstance(reply, Exception):
            raise reply
        return reply


def _moment(start_ref: str, end_ref: str, **kw: Any) -> dict[str, Any]:
    m = {
        "start_ref": start_ref,
        "end_ref": end_ref,
        "category": "news",
        "title": "The studio confirmed the sequel",
        "hook_line": "Breaking news today.",
        "description": "Announcement.",
        "rationale": "Clear news.",
        "standalone": 80,
        "hook": 75,
        "interest": 85,
        "instruction_match": 90,
    }
    m.update(kw)
    return m


def _settings(**kw: Any) -> GenerationSettings:
    return GenerationSettings(**{"min_duration": 15, "max_duration": 45, **kw})


async def _run(llm: Any, **kw: Any):
    args: dict[str, Any] = dict(
        transcript=None, scenes=None, visual=None, audio=None, vision=None, duration=120.0, instructions="",
        settings=_settings(), llm=llm, model="qwen3.5:9b" if llm is not None else None,
    )
    args.update(kw)
    return await analyze_content(**args)


# --------------------------------------------------------------------------- helpers
def test_fmt_ts() -> None:
    assert fmt_ts(201.43) == "03:21.4"
    assert fmt_ts(221.0, 0) == "03:41"
    assert fmt_ts(3801.25) == "1:03:21.2" or fmt_ts(3801.25) == "1:03:21.3"
    assert fmt_ts(59.96) == "01:00.0"


def test_plan_windows() -> None:
    assert plan_windows(200) == [(0.0, 200)]
    wins = plan_windows(730)
    assert wins[0] == (0.0, 240.0)
    assert wins[-1][1] == 730
    for (_a0, a1), (b0, _) in itertools.pairwise(wins):
        assert a1 - b0 == pytest.approx(30.0)  # overlap
    assert all(e - s <= 240 + 120 for s, e in wins)


def test_clamp_title() -> None:
    t = clamp_title("word " * 40)
    assert len(t) <= 70 and not t.endswith(" ")


def test_schema_forces_refs_and_enum() -> None:
    sch = moments_schema()
    item = sch["properties"]["moments"]["items"]
    assert "start_ref" in item["required"] and "end_ref" in item["required"]
    assert item["properties"]["category"]["enum"] == CATEGORIES
    assert "start" not in item["properties"]  # never free timestamps


def test_timeline_lines() -> None:
    tr = make_transcript(["Breaking news today.", "The studio confirmed the sequel."])
    scenes = make_scenes(20.0, every=5.0)
    audio = make_audio(20.0, peaks=[3.2])
    vision = make_vision([(0, 4.0, "A man on a stage")])
    refs = RefIndex.build(tr, vision, scenes, 20.0)
    lines, n_ref = build_window_timeline(0, 20, refs=refs, scenes=scenes, audio=audio, spans=[(8.0, 12.0, 0.5)])
    assert n_ref == 3
    assert lines[0].startswith("[S0 00:00.0–") and lines[0].endswith("Breaking news today.")
    assert "[LOUD 00:03]" in lines and "[CUT 00:05.0]" in lines and "[V0 00:04] A man on a stage" in lines
    assert "[MOTION high 00:08–00:12]" in lines


# --------------------------------------------------------------------------- analyze_content with FakeLLM
async def test_refs_mapped_to_times_and_invalid_dropped() -> None:
    tr = make_transcript(numbered_sentences(20))
    duration = tr.duration
    scenes = make_scenes(duration, every=20.0)
    vision = make_vision([(3, 45.0, "Explosion on a bridge")])
    reply = {
        "moments": [
            _moment("S2", "S6"),
            _moment("V3", "V3", category="visual", title="Bridge explosion"),
            _moment("S999", "S3"),  # unknown id → dropped
            _moment("12.5", "30"),  # free timestamps → dropped
            _moment("[S7 01:00]", "s9", category="bogus"),  # lenient ref parsing, bad category → other
        ]
    }
    llm = FakeLLM([reply])
    res = await _run(llm, transcript=tr, scenes=scenes, vision=vision, duration=duration,
                     visual=make_visual(duration), audio=make_audio(duration))
    assert res.selection_mode == "ai" and res.llm_model == "qwen3.5:9b"
    ai = [c for c in res.candidates if c.origin == ClipOrigin.AI]
    by_title = {c.title: c for c in ai}
    c = next(c for c in ai if c.start == pytest.approx(tr.segments[2].start))
    assert c.end == pytest.approx(tr.segments[6].end)
    assert c.segment_ids == [2, 3, 4, 5, 6]
    v = by_title["Bridge explosion"]
    assert (v.start, v.end) == (40.0, 60.0)  # scene containing t=45
    other = next(c for c in ai if c.start == pytest.approx(tr.segments[7].start))
    assert other.end == pytest.approx(tr.segments[9].end) and other.category == "other"
    assert len(ai) == 3
    assert not any("discarded" in w for w in res.warnings)  # internal diagnostic: logged, not shown to users
    # signal candidates are always merged
    assert any(c.origin == ClipOrigin.SIGNALS for c in res.candidates)
    # no instructions and no content types → instruction_match is not meaningful
    assert all(c.instruction_match is None for c in ai)


async def test_prompt_contains_instructions_and_timeline() -> None:
    tr = make_transcript(numbered_sentences(6), language="es")
    llm = FakeLLM([{"moments": []}])
    instr = "Busca únicamente noticias confirmadas"
    res = await _run(llm, transcript=tr, duration=tr.duration, instructions=instr,
                     settings=_settings(content_types=["news", "curiosities"]))
    assert len(llm.calls) == 1
    user = llm.calls[0]["user"]
    assert instr in user and "PRIORITY" in user
    assert "[S0 00:00.0–" in user and "Sentence0" in user
    assert "Spanish" in user  # write texts in the transcript's language
    assert "News & announcements" in user and "Curiosities" in user
    assert "15-45 seconds" in user
    assert llm.calls[0]["schema"]["required"] == ["moments"]
    assert res.selection_mode == "ai"


async def test_subtitle_language_overrides_output_language() -> None:
    tr = make_transcript(numbered_sentences(4), language="en")
    llm = FakeLLM([{"moments": []}])
    await _run(llm, transcript=tr, duration=tr.duration, settings=_settings(subtitle_language="es"))
    assert "in Spanish" in llm.calls[0]["user"]


async def test_instruction_match_kept_with_instructions() -> None:
    tr = make_transcript(numbered_sentences(10))
    llm = FakeLLM([{"moments": [_moment("S0", "S4", instruction_match=12)]}])
    res = await _run(llm, transcript=tr, duration=tr.duration, instructions="only news")
    ai = [c for c in res.candidates if c.origin == ClipOrigin.AI]
    assert ai[0].instruction_match == 12


async def test_multiple_windows_progress_and_overlap_dedupe() -> None:
    tr = make_transcript(numbered_sentences(160))  # ≈ 760 s → 4 windows
    progress: list[float] = []
    llm = FakeLLM([{"moments": [_moment("S50", "S55")]}])  # same moment from every window
    res = await _run(llm, transcript=tr, duration=tr.duration, progress=lambda f, m: progress.append(f))
    n = len(plan_windows(tr.duration))
    assert n >= 3 and len(llm.calls) == n
    assert progress == pytest.approx([(i + 1) / n for i in range(n)])
    ai = [c for c in res.candidates if c.origin == ClipOrigin.AI]
    assert len(ai) == 1  # exact duplicates from overlapping windows collapsed
    assert "part 1 of" in llm.calls[0]["user"]


async def test_signals_only_without_llm() -> None:
    duration = 300.0
    visual = make_visual(duration, motion=lambda t: 0.9 if 100 <= t <= 130 else 0.05)
    vision = make_vision([(0, 110.0, "Car chase through a market")])
    res = await _run(None, visual=visual, scenes=make_scenes(duration, 15), audio=make_audio(duration),
                     vision=vision, duration=duration, instructions="solo noticias")
    assert res.selection_mode == "signals_only" and res.llm_model is None
    assert res.candidates and all(c.origin == ClipOrigin.SIGNALS for c in res.candidates)
    top = max(res.candidates, key=lambda c: c.interest)
    assert top.start <= 115 <= top.end
    assert top.title.startswith("High-action scene at")
    assert "Car chase" in top.description
    assert "motion" in top.rationale
    assert res.warnings  # instructions could not be applied


async def test_visual_only_uses_llm_with_captions() -> None:
    duration = 200.0
    vision = make_vision([(0, 20.0, "A dragon lands"), (1, 90.0, "Castle explodes")])
    empty = make_transcript([], duration=duration)
    llm = FakeLLM([{"moments": [_moment("V1", "V1", category="visual", title="Castle explodes")]}])
    res = await _run(llm, transcript=empty, vision=vision, scenes=make_scenes(duration, 25),
                     visual=make_visual(duration), duration=duration)
    assert res.selection_mode == "ai"
    user = llm.calls[0]["user"]
    assert "[V1 01:30] Castle explodes" in user and "no dialogue" in user
    c = next(c for c in res.candidates if c.title == "Castle explodes")
    assert (c.start, c.end) == (75.0, 100.0)


async def test_sparse_speech_with_captions_is_judged_visually() -> None:
    """A few isolated (often hallucinated) lines in 3 minutes are not dialogue: visual prompt + ≥1 moment."""
    duration = 180.0
    vision = make_vision([(0, 20.0, "A rabbit wakes up"), (1, 90.0, "A squirrel throws a nut")])
    sparse = make_transcript(["Thank you.", "The End"], t0=60.0, duration=duration)
    llm = FakeLLM([{"moments": [_moment("V1", "V1", category="visual", title="Nut attack")]}])
    res = await _run(llm, transcript=sparse, vision=vision, scenes=make_scenes(duration, 25),
                     visual=make_visual(duration), duration=duration)
    call = llm.calls[0]
    assert "little or no dialogue" in call["user"]
    assert call["schema"]["properties"]["moments"]["minItems"] == 1  # no instructions → at least one moment
    assert any(c.title == "Nut attack" for c in res.candidates)


async def test_instructions_allow_empty_answer() -> None:
    tr = make_transcript(numbered_sentences(20))
    llm = FakeLLM([{"moments": []}])
    await _run(llm, transcript=tr, duration=tr.duration, instructions="Only confirmed news")
    assert "minItems" not in llm.calls[0]["schema"]["properties"]["moments"]
    assert "little or no dialogue" not in llm.calls[0]["user"]


async def test_no_speech_no_captions_falls_back_to_signals() -> None:
    llm = FakeLLM([{"moments": []}])
    res = await _run(llm, visual=make_visual(200.0), duration=200.0)
    assert res.selection_mode == "signals_only" and not llm.calls


async def test_bad_window_is_skipped_but_all_bad_raises() -> None:
    tr = make_transcript(numbered_sentences(160))
    bad = AppError(ErrorCode.LLM_BAD_RESPONSE, "bad", recoverable=True)
    llm = FakeLLM([bad, {"moments": [_moment("S100", "S104")]}])
    res = await _run(llm, transcript=tr, duration=tr.duration)
    assert any("could not be analysed" in w for w in res.warnings)
    with pytest.raises(AppError) as ei:
        await _run(FakeLLM([bad]), transcript=tr, duration=tr.duration)
    assert ei.value.code == ErrorCode.LLM_BAD_RESPONSE


async def test_model_missing_propagates() -> None:
    tr = make_transcript(numbered_sentences(5))
    with pytest.raises(AppError) as ei:
        await _run(FakeLLM([], installed=False), transcript=tr, duration=tr.duration)
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED and ei.value.recoverable


async def test_cancellation_between_windows() -> None:
    tr = make_transcript(numbered_sentences(160))
    token = CancelToken()

    class CancellingLLM(FakeLLM):
        async def chat_json(self, *a: Any, **kw: Any) -> dict:
            token.cancel()
            await asyncio.sleep(0)
            return {"moments": []}

    with pytest.raises(AppError) as ei:
        await _run(CancellingLLM([]), transcript=tr, duration=tr.duration, token=token)
    assert ei.value.code == ErrorCode.CANCELLED


# --------------------------------------------------------------------------- signal candidates
def test_signal_candidates_peak_windows() -> None:
    duration = 600.0
    visual = make_visual(duration, motion=lambda t: 0.8 if 300 <= t <= 340 else 0.05)
    audio = make_audio(duration, level=lambda t: -12.0 if 305 <= t <= 335 else -35.0, peaks=[310.0, 320.0])
    cands = signal_candidates(make_scenes(duration, 20), visual, audio, None, duration, _settings())
    assert 3 <= len(cands) <= 20
    top = max(cands, key=lambda c: c.interest)
    assert top.start < 320 < top.end
    assert top.end - top.start == pytest.approx(30.0)  # (15 + 45) / 2
    for a, b in zip(sorted(cands, key=lambda c: c.start), sorted(cands, key=lambda c: c.start)[1:], strict=False):
        assert a.end <= b.start + 1e-6  # non-overlapping
    assert all(0 <= c.interest <= 100 and 0 <= c.hook <= 100 and 0 <= c.standalone <= 100 for c in cands)
    quiet = min(cands, key=lambda c: c.interest)
    assert top.interest > quiet.interest and top.hook >= quiet.hook


def test_signal_candidate_titles_follow_the_output_language() -> None:
    from app.services.semantic import SIGNAL_TITLE_TIME_RE

    duration = 300.0
    visual = make_visual(duration, motion=lambda t: 0.8 if 100 <= t <= 140 else 0.05)
    es = signal_candidates(make_scenes(duration, 20), visual, None, None, duration, _settings(), language="es-ES")
    en = signal_candidates(make_scenes(duration, 20), visual, None, None, duration, _settings(), language="ja")
    assert es and all(" en el " in c.title and SIGNAL_TITLE_TIME_RE.search(c.title) for c in es)
    assert "audio/vídeo" in es[0].description
    assert all(" at " in c.title for c in en)  # unsupported language → English
    assert SIGNAL_TITLE_TIME_RE.sub(lambda m: f"{m.group(1)}01:02", "Scène d'action à 03:40") == "Scène d'action à 01:02"


def test_signal_candidates_need_signals() -> None:
    assert signal_candidates(None, None, None, None, 100.0, _settings()) == []
