"""YouTube chapters + "Most replayed" heatmap as analysis input (services.audience)."""

from __future__ import annotations

from app.schemas.analysis import ClipCandidate
from app.schemas.composition import SourceRangeMap
from app.schemas.media import SourceMetadata
from app.schemas.settings import GenerationSettings
from app.services import audience
from app.services.metadata import metadata_from_info
from app.services.semantic import build_user_prompt, fmt_ts


def _meta(heat: list[float], bucket: float = 10.0, chapters: list[tuple[float, float, str]] | None = None
          ) -> SourceMetadata:
    return SourceMetadata(
        source_type="youtube", url="https://youtube.com/watch?v=x", title="t", duration=bucket * len(heat),
        heatmap=[{"start": i * bucket, "end": (i + 1) * bucket, "value": v} for i, v in enumerate(heat)],
        chapters=[{"start": s, "end": e, "title": t} for s, e, t in chapters or []],
    )


def _cand(start: float, end: float, interest: float = 50.0) -> ClipCandidate:
    return ClipCandidate(start=start, end=end, title="x", description="", rationale="", category="c",
                         interest=interest, hook=50, standalone=50)


def test_metadata_parses_ytdlp_heatmap() -> None:
    info = {"id": "abc", "extractor_key": "Youtube", "title": "T", "duration": 20,
            "heatmap": [{"start_time": 0.0, "end_time": 10.0, "value": 0.2},
                        {"start_time": 10.0, "end_time": 20.0, "value": 1.3},
                        {"start_time": 5, "end_time": 5, "value": 0.5},  # empty → dropped
                        {"bad": 1}]}
    meta = metadata_from_info(info, "https://youtube.com/watch?v=abc")
    assert meta.heatmap == [{"start": 0.0, "end": 10.0, "value": 0.2}, {"start": 10.0, "end": 20.0, "value": 1.0}]
    assert metadata_from_info({"id": "x", "title": "T"}, "https://example.com/v").heatmap == []


def test_no_data_means_no_audience() -> None:
    assert audience.from_metadata(None, [], 100) is None
    assert audience.from_metadata(_meta([]), [], 100) is None


def test_maps_original_time_to_work_time_and_drops_parts_not_imported() -> None:
    meta = _meta([0.1] * 10, chapters=[(0, 50, "Intro"), (50, 100, "Boss fight")])
    meta.heatmap[6]["value"] = 1.0  # 60-70 s original
    # only 50-80 s of the original was imported → work 0-30
    maps = [SourceRangeMap(work_start=0, orig_start=50, duration=30)]
    aud = audience.from_metadata(meta, maps, 30.0)
    assert aud is not None
    assert [(c.start, c.end, c.title) for c in aud.chapters] == [(0.0, 30.0, "Boss fight")]
    assert [(b.start, b.end) for b in aud.replay] == [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0)]
    assert aud.replay[1].value == 1.0


def test_boost_only_raises_replayed_stretches() -> None:
    aud = audience.from_metadata(_meta([0.1, 0.1, 0.1, 1.0, 0.1, 0.1]), [], 60.0)
    hot, cold = _cand(30, 40), _cand(0, 10)
    boosted = audience.boost_candidates([hot, cold], aud)
    assert boosted[0].interest == 50 + audience.MAX_INTEREST_BONUS
    assert boosted[1].interest == 50
    assert audience.boost_candidates([_cand(30, 40, 95)], aud)[0].interest == 100  # capped
    assert audience.boost_candidates([hot], None) == [hot]


def test_prompt_lines_list_chapters_and_hot_spots_in_the_window() -> None:
    aud = audience.from_metadata(
        _meta([0.2, 0.9, 0.95, 0.1, 0.6, 0.1], chapters=[(0, 30, "Setup"), (30, 60, "Chase")]), [], 60.0)
    lines = audience.prompt_lines(aud, 0, 60)
    assert lines[0] == "CHAPTERS (set by the creator): 00:00 Setup; 00:30 Chase"
    assert "00:10–00:30 (95)" in lines[1] and "00:40–00:50 (60)" in lines[1]
    assert lines[1].index("00:10–00:30") < lines[1].index("00:40–00:50")  # hottest first
    assert fmt_ts(10, 0) == "00:10"  # same clock as the timeline refs
    assert audience.prompt_lines(aud, 0, 9) == ["CHAPTERS (set by the creator): 00:00 Setup"]
    assert audience.prompt_lines(None, 0, 60) == []


def test_user_prompt_includes_audience_before_the_timeline() -> None:
    prompt = build_user_prompt(lines=["[S1] 00:00 hello"], part=1, parts=1, w_start=0, w_end=60, duration=60,
                               instructions="", settings=GenerationSettings(), out_language="English",
                               max_moments=3, visual_only=False, audience_lines=["CHAPTERS (set by the creator): x"])
    assert prompt.index("CHAPTERS") < prompt.index("TIMELINE:")


def test_digest_changes_with_data() -> None:
    a = audience.from_metadata(_meta([0.1, 0.9]), [], 20.0)
    b = audience.from_metadata(_meta([0.9, 0.1]), [], 20.0)
    assert audience.digest(None) is None
    assert audience.digest(a) != audience.digest(b)
