"""Unit tests for ClipSelectionService: snapping, scoring, dedupe, counting, instruction filtering."""

from __future__ import annotations

import random

import pytest

from app.schemas.analysis import AnalysisResult, ClipCandidate, ClipScores
from app.schemas.common import ClipOrigin
from app.schemas.settings import GenerationSettings
from app.services.selection import (
    MAX_OVERLAP_S,
    PAD_AFTER_S,
    PAD_BEFORE_S,
    RangeFeatures,
    Scored,
    WordIndex,
    auto_count,
    card_fraction,
    dedupe,
    instructions_are_restrictive,
    lemma_set,
    make_hashtags,
    overlap_s,
    resolve_overlaps,
    score_candidate,
    select_clips,
    sentence_form_score,
    snap_boundaries,
    trim_against,
)
from tests.ai_fixtures import make_audio, make_scenes, make_transcript, make_visual, numbered_sentences


def _sentence_spans(tr) -> list[tuple[float, float]]:
    return [(s.words[0].start, s.words[-1].end) for s in tr.segments]


def _cand(start: float, end: float, **kw) -> ClipCandidate:
    base = dict(
        title="A moment",
        description="desc",
        rationale="why",
        category="explanation",
        interest=70.0,
        hook=60.0,
        standalone=70.0,
        origin=ClipOrigin.AI,
    )
    base.update(kw)
    return ClipCandidate(start=start, end=end, **base)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- snapping
@pytest.fixture()
def speech():
    # 40 sentences of 12 words → each ≈ 4.2 s; total ≈ 192 s
    tr = make_transcript(numbered_sentences(40))
    return tr, tr.duration


def test_snap_never_mid_sentence_and_respects_bounds(speech) -> None:
    tr, duration = speech
    spans = _sentence_spans(tr)
    words = [w for s in tr.segments for w in s.words]
    rng = random.Random(7)
    for _ in range(200):
        a = rng.uniform(0, duration - 30)
        b = a + rng.uniform(5, 90)
        s, e = snap_boundaries(
            a, b, transcript=tr, scenes=None, audio=None, min_d=20, max_d=45, duration=duration
        )
        assert 20 - 1e-6 <= e - s <= 45 + 1e-6, (a, b, s, e)
        # start lies within the padding before a sentence's first word
        assert any(0 <= st - s <= PAD_BEFORE_S + 1e-6 for st, _ in spans), (a, s)
        # end lies within the padding after a sentence's last word
        assert any(0 <= e - en <= PAD_AFTER_S + 1e-6 for _, en in spans), (b, e)
        # no word is cut
        for w in words:
            assert not (w.start < s < w.end) and not (w.start < e < w.end)


def test_snap_moves_start_back_to_sentence_start(speech) -> None:
    tr, duration = speech
    seg = tr.segments[5]
    mid = (seg.start + seg.end) / 2
    s, _e = snap_boundaries(
        mid, mid + 25, transcript=tr, scenes=None, audio=None, min_d=15, max_d=60, duration=duration
    )
    assert s == pytest.approx(seg.start - PAD_BEFORE_S, abs=1e-3)


def test_snap_padding_never_enters_neighbouring_words() -> None:
    # sentences separated only by punctuation with a 0.1 s gap: padding must stop at the neighbours
    tr = make_transcript(numbered_sentences(20), sentence_gap=0.1)
    words = [w for s in tr.segments for w in s.words]
    seg = tr.segments[4]
    s, e = snap_boundaries(
        seg.start, tr.segments[9].end, transcript=tr, scenes=None, audio=None, min_d=10, max_d=60,
        duration=tr.duration,
    )
    prev_word_end = max(w.end for w in words if w.end <= seg.start)
    next_word_start = min(w.start for w in words if w.start >= tr.segments[9].end)
    assert s >= prev_word_end - 1e-6
    assert e <= next_word_start + 1e-6


def test_snap_to_scene_cut_without_speech() -> None:
    scenes = make_scenes(120.0, every=10.0)  # cuts at 10, 20, ...
    s, e = snap_boundaries(
        31.2, 58.6, transcript=None, scenes=scenes, audio=None, min_d=15, max_d=60, duration=120.0
    )
    assert s == pytest.approx(30.0)
    assert e == pytest.approx(60.0)


def test_snap_without_nearby_cut_keeps_time_and_extends_to_min() -> None:
    scenes = make_scenes(120.0, every=40.0)  # cuts at 40, 80
    s, e = snap_boundaries(
        13.0, 20.0, transcript=None, scenes=scenes, audio=None, min_d=25, max_d=60, duration=120.0
    )
    assert s == pytest.approx(13.0)
    assert e == pytest.approx(40.0)  # earliest scene boundary satisfying min_d (≥ 38 s)


def test_snap_clamps_to_video_and_short_video() -> None:
    s, e = snap_boundaries(-5, 500, transcript=None, scenes=None, audio=None, min_d=10, max_d=30, duration=100)
    assert s >= 0 and e <= 100 and e - s <= 30 + 1e-6
    s, e = snap_boundaries(2, 4, transcript=None, scenes=None, audio=None, min_d=10, max_d=30, duration=8)
    assert (s, e) == (0.0, 8.0)


def test_snap_near_video_end_moves_start_back(speech) -> None:
    tr, duration = speech
    s, e = snap_boundaries(
        duration - 5, duration, transcript=tr, scenes=None, audio=None, min_d=20, max_d=40, duration=duration
    )
    assert e <= duration and e - s >= 20 - 1e-6


# --------------------------------------------------------------------------- scoring
def _feats(**kw) -> RangeFeatures:
    base = dict(
        words=[],
        words_per_s=2.5,
        silence_ratio=0.1,
        cuts_per_min=6.0,
        loud3=0.5,
        motion3=0.5,
        sharpness=0.6,
        brightness=0.5,
        motion=0.2,
        first_sentence="This is a sentence.",
    )
    base.update(kw)
    return RangeFeatures(**base)  # type: ignore[arg-type]


def _score(cand: ClipCandidate, feats: RangeFeatures | None = None, **kw) -> ClipScores:
    args = dict(source_height=1080, instructions="", has_content_types=False, llm_used=True)
    args.update(kw)
    return score_candidate(cand, feats or _feats(), **args)  # type: ignore[arg-type]


def test_scores_monotonic() -> None:
    lo, hi = _score(_cand(0, 30, interest=40)), _score(_cand(0, 30, interest=90))
    assert hi.overall > lo.overall and hi.interest > lo.interest
    lo, hi = _score(_cand(0, 30, hook=20)), _score(_cand(0, 30, hook=95))
    assert hi.hook > lo.hook and hi.overall > lo.overall
    lo, hi = _score(_cand(0, 30, standalone=20)), _score(_cand(0, 30, standalone=95))
    assert hi.retention > lo.retention
    lo, hi = _score(_cand(0, 30), _feats(loud3=0.1, motion3=0.1)), _score(_cand(0, 30), _feats(loud3=0.9, motion3=0.9))
    assert hi.hook > lo.hook
    lo, hi = _score(_cand(0, 30), source_height=720), _score(_cand(0, 30), source_height=1080)
    assert hi.visual_quality > lo.visual_quality
    lo, hi = _score(_cand(0, 30), _feats(sharpness=0.2)), _score(_cand(0, 30), _feats(sharpness=0.9))
    assert hi.visual_quality > lo.visual_quality
    lo, hi = _score(_cand(0, 30), _feats(brightness=0.03)), _score(_cand(0, 30), _feats(brightness=0.5))
    assert hi.visual_quality > lo.visual_quality
    lo, hi = _score(_cand(0, 30), _feats(silence_ratio=0.7)), _score(_cand(0, 30), _feats(silence_ratio=0.05))
    assert hi.retention > lo.retention
    lo, hi = _score(_cand(0, 30), _feats(words_per_s=0.8)), _score(_cand(0, 30), _feats(words_per_s=2.8))
    assert hi.retention > lo.retention


def test_instruction_match_blends_strongly_with_instructions() -> None:
    lo = _score(_cand(0, 30, instruction_match=10), instructions="only confirmed news")
    hi = _score(_cand(0, 30, instruction_match=95), instructions="only confirmed news")
    assert hi.overall - lo.overall > 30
    # without instructions the match does not matter
    a = _score(_cand(0, 30, instruction_match=10))
    b = _score(_cand(0, 30, instruction_match=95))
    assert a.overall == b.overall


def test_scores_clamped() -> None:
    sc = _score(_cand(0, 30, interest=100, hook=100, standalone=100, instruction_match=100),
                _feats(loud3=1, motion3=1, sharpness=1.0, motion=5.0), source_height=4000)
    for v in (sc.interest, sc.hook, sc.retention, sc.visual_quality, sc.overall):
        assert 0 <= v <= 100


def test_sentence_form() -> None:
    plain = sentence_form_score("We walked home.")
    assert sentence_form_score("Why did they cancel it?") > plain  # type: ignore[operator]
    assert sentence_form_score("They sold 3 million copies.") > plain  # type: ignore[operator]
    assert sentence_form_score("¿Sabías que el juego nunca salió?") > plain  # type: ignore[operator]
    assert sentence_form_score("") is None


# --------------------------------------------------------------------------- dedupe / count
def _scored(start: float, end: float, overall: float, text: str = "") -> Scored:
    sc = ClipScores(interest=50, retention=50, visual_quality=50, hook=50, overall=overall)
    return Scored(_cand(start, end), start, end, sc, text, lemma_set(text))


def test_dedupe_temporal_iou_keeps_best() -> None:
    items = [_scored(10, 40, 60), _scored(12, 42, 80), _scored(100, 130, 50)]
    kept = dedupe(items)
    assert [(k.start, k.scores.overall) for k in kept] == [(12, 80), (100, 50)]


def test_dedupe_text_similarity() -> None:
    text = "the developers confirmed the release date for the expansion during the livestream yesterday evening"
    other = "completely different words about cooking pasta with tomatoes garlic basil olive and parmesan cheese"
    kept = dedupe([_scored(0, 30, 70, text), _scored(200, 230, 65, text), _scored(400, 430, 60, other)])
    assert [k.start for k in kept] == [0, 400]
    # short but identical lines (repeated content) are duplicates too; short different lines are not
    short = "Memory overrated, 90%. Captain, we have to abort. The world's changed, Celia."
    kept2 = dedupe([_scored(500, 525, 77, short), _scored(1230, 1255, 76, short.replace(",", "!")),
                    _scored(1500, 1525, 70, "Robots memory synced and locked. This is pretty freaky.")])
    assert [k.start for k in kept2] == [500, 1500]


def test_auto_count() -> None:
    # 10 min video → base ≈ 7, but limited by what passes min_score
    assert auto_count([80, 75, 60, 50, 45], 600, 40) == 5
    assert auto_count([90] * 20, 600, 40) == 12
    assert auto_count([60] * 20, 600, 40) == 7
    # short video: base 3 but at least 5 when 5+ candidates reach 0.8 * min_score
    assert auto_count([50, 48, 45, 34, 33, 10], 180, 40) == 5
    assert auto_count([50, 48, 10, 5], 180, 40) == 2


def test_restrictive_detection() -> None:
    assert instructions_are_restrictive("Busca únicamente noticias confirmadas")
    assert instructions_are_restrictive("Ignora las introducciones y promociones del creador")
    assert instructions_are_restrictive("Find only confirmed news")
    assert not instructions_are_restrictive("Prefer funny moments")
    assert not instructions_are_restrictive("")


def test_hashtags() -> None:
    tags = make_hashtags("news", "Nintendo confirms Zelda sequel", "nintendo confirmed the zelda sequel today")
    assert 3 <= len(tags) <= 6
    assert all(t.startswith("#") for t in tags)
    assert len({t.lower() for t in tags}) == len(tags)
    assert "#news" in tags and "#zelda" in tags
    assert 3 <= len(make_hashtags("other", "", "")) <= 6


# --------------------------------------------------------------------------- select_clips end-to-end
def _analysis(cands: list[ClipCandidate], mode: str = "ai") -> AnalysisResult:
    return AnalysisResult(llm_model="m" if mode == "ai" else None, instructions="", selection_mode=mode,
                          candidates=cands)


def test_select_clips_pipeline(speech) -> None:
    tr, duration = speech
    segs = tr.segments
    cands = [
        _cand(segs[0].start, segs[6].end, interest=90, title="Best"),
        _cand(segs[1].start, segs[7].end, interest=60, title="Overlapping"),  # dup by IoU
        _cand(segs[15].start + 1.0, segs[21].end - 1.0, interest=80, title="Second"),
        _cand(segs[30].start, segs[36].end, interest=10, hook=10, standalone=10, title="Weak"),
    ]
    settings = GenerationSettings(min_duration=20, max_duration=40, clip_count="auto", min_score=50)
    out = select_clips(
        _analysis(cands),
        transcript=tr,
        scenes=make_scenes(duration, 15.0),
        visual=make_visual(duration),
        audio=make_audio(duration),
        duration=duration,
        settings=settings,
        instructions="",
        source_height=1080,
    )
    titles = [p.title for p in out]
    assert "Best" in titles and "Second" in titles and "Overlapping" not in titles
    assert [p.rank for p in out] == list(range(1, len(out) + 1))
    assert all(out[i].scores.overall >= out[i + 1].scores.overall for i in range(len(out) - 1))
    for p in out:
        assert 20 - 1e-6 <= p.end - p.start <= 40 + 1e-6
        assert p.transcript_excerpt and p.transcript_excerpt.endswith(".")
        assert 3 <= len(p.hashtags) <= 6


def test_select_clips_count_int(speech) -> None:
    tr, duration = speech
    segs = tr.segments
    cands = [_cand(segs[i].start, segs[i + 5].end, interest=50 + i) for i in range(0, 36, 6)]
    settings = GenerationSettings(min_duration=15, max_duration=40, clip_count=2, min_score=0)
    out = select_clips(_analysis(cands), transcript=tr, scenes=None, visual=None, audio=None,
                       duration=duration, settings=settings, instructions="")
    assert len(out) == 2
    assert out[0].scores.overall >= out[1].scores.overall


def test_restrictive_instructions_drop_mismatches_and_signals(speech) -> None:
    tr, duration = speech
    segs = tr.segments
    cands = [
        _cand(segs[0].start, segs[6].end, instruction_match=95, title="Confirmed news"),
        _cand(segs[10].start, segs[16].end, instruction_match=10, interest=99, title="Rumour"),
        _cand(segs[20].start, segs[26].end, origin=ClipOrigin.SIGNALS, title="High-action scene at 01:10"),
    ]
    settings = GenerationSettings(min_duration=15, max_duration=40, clip_count="auto", min_score=0)
    out = select_clips(_analysis(cands), transcript=tr, scenes=None, visual=None, audio=None,
                       duration=duration, settings=settings, instructions="Busca únicamente noticias confirmadas")
    assert [p.title for p in out] == ["Confirmed news"]
    assert out[0].scores.instruction_match == 95

    # non-restrictive wording keeps everything but ranks by match
    out = select_clips(_analysis(cands), transcript=tr, scenes=None, visual=None, audio=None,
                       duration=duration, settings=settings, instructions="Prefer confirmed news")
    assert len(out) == 3 and out[0].title == "Confirmed news"


def test_signals_only_ignores_instruction_blend() -> None:
    duration = 120.0
    cands = [_cand(10, 40, origin=ClipOrigin.SIGNALS, category="visual", title="High-action scene at 00:10")]
    settings = GenerationSettings(min_duration=20, max_duration=40, min_score=0)
    out = select_clips(_analysis(cands, mode="signals_only"), transcript=None, scenes=make_scenes(duration),
                       visual=make_visual(duration), audio=None, duration=duration, settings=settings,
                       instructions="only news")
    assert len(out) == 1 and out[0].origin == ClipOrigin.SIGNALS
    assert out[0].scores.instruction_match is None


def test_word_index_sentence_flags() -> None:
    tr = make_transcript(["Hello there friend.", "How are you"], sentence_gap=0.1)
    wi = WordIndex.build(tr)
    assert wi.is_sent_start == [True, False, False, True, False, False]
    assert wi.is_sent_end == [False, False, True, False, False, True]
    assert wi.inside_sentence(0.5) and not wi.inside_sentence(wi.toks[2].end + 0.01)


def test_signal_title_time_follows_snapped_start() -> None:
    duration = 120.0
    cands = [_cand(9.0, 39.0, origin=ClipOrigin.SIGNALS, category="visual", title="Loud, intense moment at 00:09",
                   description="On screen: a robot fights a soldier on a bridge.", hook_line="a robot fights")]
    settings = GenerationSettings(min_duration=20, max_duration=40, min_score=0)
    out = select_clips(_analysis(cands, mode="signals_only"), transcript=None, scenes=make_scenes(duration),
                       visual=make_visual(duration), audio=None, duration=duration, settings=settings,
                       instructions="")
    assert out[0].start == pytest.approx(10.0)  # snapped to the scene cut
    assert out[0].title == "Loud, intense moment at 00:10"
    assert "#loud" not in out[0].hashtags and "#robot" in out[0].hashtags


# --------------------------------------------------------------------------- overlap resolution
def _no_rescore(x: Scored, s: float, e: float) -> Scored:
    return Scored(x.cand, s, e, x.scores, x.excerpt, x.lemmas)


def _assert_no_overlap(items: list[tuple[float, float]]) -> None:
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            assert overlap_s(a, b) <= MAX_OVERLAP_S + 1e-6, (a, b)


def test_partial_overlap_trimmed_at_sentence_boundary(speech) -> None:
    """The 147.6–171.2 / 169.8–193.5 case: the weaker clip loses the shared sentence(s), cut at a boundary."""
    tr, duration = speech
    words = WordIndex.build(tr)
    spans = _sentence_spans(tr)
    best = _scored(spans[10][0] - 0.1, spans[15][1] + 0.3, 80)
    weak = _scored(spans[14][0] - 0.1, spans[20][1] + 0.3, 60)  # shares sentences 14-15 (≈ 8 s)
    assert overlap_s((best.start, best.end), (weak.start, weak.end)) > 5
    kept = resolve_overlaps([weak, best], words=words, scenes=None, min_d=15, duration=duration,
                            rescore=_no_rescore)
    assert [k.scores.overall for k in kept] == [80, 60]
    k_best, k_weak = kept
    assert (k_best.start, k_best.end) == (best.start, best.end)  # the stronger clip is untouched
    assert overlap_s((k_best.start, k_best.end), (k_weak.start, k_weak.end)) <= MAX_OVERLAP_S
    assert k_weak.end == weak.end and k_weak.end - k_weak.start >= 15
    # the trimmed start is right before a sentence's first word (padding only), never mid-sentence
    assert any(0 <= st - k_weak.start <= PAD_BEFORE_S + 1e-6 for st, _ in spans), k_weak.start
    assert not words.inside_sentence(k_weak.start)


def test_overlap_trim_keeps_part_before_the_stronger_clip(speech) -> None:
    tr, duration = speech
    words = WordIndex.build(tr)
    spans = _sentence_spans(tr)
    best = _scored(spans[20][0] - 0.1, spans[26][1] + 0.3, 90)
    weak = _scored(spans[12][0] - 0.1, spans[22][1] + 0.3, 50)
    kept = resolve_overlaps([best, weak], words=words, scenes=None, min_d=15, duration=duration,
                            rescore=_no_rescore)
    assert len(kept) == 2
    w = kept[1]
    assert w.start == weak.start
    assert overlap_s((w.start, w.end), (best.start, best.end)) <= MAX_OVERLAP_S
    # ends after a sentence (in the pause before the next one), never inside it
    assert any(0 <= w.end - en <= PAD_AFTER_S + 1e-6 for _, en in spans), w.end
    assert not words.inside_sentence(w.end) and words.word_containing(w.end) is None


def test_overlap_drops_weaker_clip_when_remainder_too_short(speech) -> None:
    tr, duration = speech
    words = WordIndex.build(tr)
    spans = _sentence_spans(tr)
    best = _scored(spans[10][0] - 0.1, spans[16][1] + 0.3, 80)
    inside = _scored(spans[11][0] - 0.1, spans[15][1] + 0.3, 70)  # contained: nothing left
    tail = _scored(spans[13][0] - 0.1, spans[18][1] + 0.3, 60)  # only ≈ 8 s would remain (< 15 s)
    kept = resolve_overlaps([best, inside, tail], words=words, scenes=None, min_d=15, duration=duration,
                            rescore=_no_rescore)
    assert [k.scores.overall for k in kept] == [80]


def test_small_overlap_is_tolerated(speech) -> None:
    tr, duration = speech
    best = _scored(10.0, 40.0, 80)
    near = _scored(39.2, 70.0, 60)  # 0.8 s shared padding: allowed
    kept = resolve_overlaps([best, near], words=WordIndex.build(tr), scenes=None, min_d=15, duration=duration,
                            rescore=_no_rescore)
    assert [(k.start, k.end) for k in kept] == [(10.0, 40.0), (39.2, 70.0)]


def test_overlap_trim_uses_scene_cut_without_speech() -> None:
    words = WordIndex.build(None)
    scenes = make_scenes(200.0, 10.0)  # cuts every 10 s
    got = trim_against((25.0, 70.0), (10.0, 42.0), words=words, cuts=list(scenes.cut_times), min_d=15,
                       duration=200.0)
    assert got is not None
    assert got == (50.0, 70.0)  # first scene cut after the stronger clip; no padding without speech
    # no scene cut available → cut exactly where the stronger clip ends
    assert trim_against((25.0, 70.0), (10.0, 42.0), words=words, cuts=[], min_d=15, duration=200.0) == (42.0, 70.0)


def test_select_clips_never_returns_overlapping_clips(speech) -> None:
    tr, duration = speech
    segs = tr.segments
    rng = random.Random(3)
    cands = []
    for i in range(14):
        a = rng.randint(0, len(segs) - 9)
        b = a + rng.randint(4, 8)
        cands.append(_cand(segs[a].start + rng.uniform(-1, 1), segs[b].end, interest=40 + i * 3,
                           title=f"Moment {i}"))
    settings = GenerationSettings(min_duration=15, max_duration=40, clip_count="auto", min_score=0)
    out = select_clips(_analysis(cands), transcript=tr, scenes=make_scenes(duration, 15.0),
                       visual=make_visual(duration), audio=make_audio(duration), duration=duration,
                       settings=settings, instructions="", source_height=720)
    assert len(out) >= 3
    _assert_no_overlap([(p.start, p.end) for p in out])
    words = WordIndex.build(tr)
    for p in out:
        assert 15 - 1e-6 <= p.end - p.start <= 40 + 1e-6
        assert words.word_containing(p.start) is None and words.word_containing(p.end) is None
        assert p.transcript_excerpt.endswith(".")


# --------------------------------------------------------------------------- title cards
def _visual_with_card(duration: float, card: tuple[float, float]):
    """Normal footage except a dark, static, colourless card (like a film title) in ``card``."""
    v = make_visual(duration, rate=2.0, motion=0.1, brightness=0.4, colorfulness=0.5)
    for smp in v.samples:
        if card[0] <= smp.t < card[1]:
            smp.brightness, smp.motion, smp.colorfulness, smp.faces = 0.06, 0.002, 0.04, 0
    return v


def test_card_fraction_detects_dark_static_title_card() -> None:
    v = _visual_with_card(60.0, (10.0, 20.0))
    assert card_fraction(v, 10.0, 20.0) == 1.0
    assert card_fraction(v, 0.0, 10.0) == 0.0
    assert 0.2 < card_fraction(v, 5.0, 35.0) < 0.4
    assert card_fraction(None, 0.0, 10.0) == 0.0


def test_card_fraction_ignores_dark_footage_with_motion_or_faces() -> None:
    v = make_visual(20.0, rate=2.0, motion=0.1, brightness=0.05, colorfulness=0.03)  # dark night scene, moving
    assert card_fraction(v, 0.0, 20.0) == 0.0
    still_face = make_visual(20.0, rate=2.0, motion=0.001, brightness=0.05, colorfulness=0.03, faces=1)
    assert card_fraction(still_face, 0.0, 20.0) == 0.0


def test_select_clips_drops_candidates_that_contain_a_title_card(speech) -> None:
    tr, duration = speech
    segs = tr.segments
    a, b = segs[0], segs[6]
    cands = [
        _cand(a.start, b.end, interest=95, title="Has title card"),
        _cand(segs[15].start, segs[21].end, interest=70, title="Clean"),
    ]
    settings = GenerationSettings(min_duration=15, max_duration=40, clip_count="auto", min_score=0)
    out = select_clips(_analysis(cands), transcript=tr, scenes=None,
                       visual=_visual_with_card(duration, (a.start, b.end)), audio=None,
                       duration=duration, settings=settings, instructions="")
    assert [p.title for p in out] == ["Clean"]
