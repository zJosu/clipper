"""Subtitle cues, ASS/SRT writers, retiming and translation (fake LLM)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.analysis import Segment, Transcript, Word
from app.schemas.editing import SubtitleCue, SubtitleStyle, SubtitleTrack, SubtitleWord
from app.services import subtitles as st


def _w(start: float, end: float, text: str) -> Word:
    return Word(start=start, end=end, text=text)


def _transcript(words: list[Word], language: str = "en") -> Transcript:
    return Transcript(model="test", language=language, duration=1000,
                      segments=[Segment(id=0, start=words[0].start, end=words[-1].end,
                                        text="".join(w.text for w in words), words=words)])


# --------------------------------------------------------------------------- presets / fonts
def test_presets_complete() -> None:
    assert set(st.PRESETS) == {"bold_pop", "clean", "karaoke_violet", "boxed", "minimal"}
    for key, style in st.PRESETS.items():
        assert isinstance(style, SubtitleStyle) and style.preset == key
        assert style.font_family in st.FONT_FAMILIES
    assert st.PRESETS["karaoke_violet"].highlight_color == "#8B5CF6"
    assert st.PRESETS["bold_pop"].font_family == "Montserrat" and st.PRESETS["bold_pop"].font_weight == 800
    assert st.PRESETS["boxed"].box_color is not None


def test_resolve_ass_font_static_weights() -> None:
    f = st.resolve_ass_font("Montserrat", 800)
    assert (f.fontname, f.bold, f.weight, f.file) == ("Montserrat ExtraBold", 0, 800, "Montserrat-ExtraBold.ttf")
    assert st.resolve_ass_font("Montserrat", 700).fontname == "Montserrat"
    assert st.resolve_ass_font("Montserrat", 700).bold == -1
    assert st.resolve_ass_font("Inter", 600).fontname == "Inter SemiBold"
    assert st.resolve_ass_font("Poppins", 900).fontname == "Poppins Black"
    assert st.resolve_ass_font("Bebas Neue", 800) == st.AssFont("Bebas Neue", 0, 400, "BebasNeue-Regular.ttf")
    assert st.resolve_ass_font("Anton", 400).file == "Anton-Regular.ttf"
    # unknown family → name passed through (libass falls back), no crash
    assert st.resolve_ass_font("Nope", 800).file is None


# --------------------------------------------------------------------------- cue building
def test_build_track_grouping_rules() -> None:
    words = [
        _w(10.0, 10.3, " Hello"), _w(10.3, 10.6, " there,"), _w(10.6, 10.9, " my"), _w(10.9, 11.2, " friend."),
        _w(11.3, 11.6, " This"), _w(11.6, 11.9, " is"),
        # pause ≥ 0.5 s breaks the cue
        _w(12.6, 12.9, " great"), _w(12.9, 13.0, " news"),
        _w(30.0, 30.5, " outside"),  # outside the clip
    ]
    tr = _transcript(words)
    style = SubtitleStyle(max_words_per_cue=3, max_chars_per_line=22)
    track = st.build_track(tr, 10.0, 20.0, style, None)
    assert track.language == "en"
    assert [c.text for c in track.cues] == ["Hello there, my", "friend.", "This is", "great news"]
    first = track.cues[0]
    assert (first.start, first.end) == (0.0, 0.9)  # clip-relative
    assert [w.text for w in first.words] == ["Hello", "there,", "my"]
    assert [c.id for c in track.cues] == [1, 2, 3, 4]
    for c in track.cues:
        assert st.MIN_CUE_S - 1e-9 <= c.end - c.start <= st.MAX_CUE_S + 1e-9


def test_build_track_char_limit_and_min_duration() -> None:
    words = [_w(0.0, 0.1, " Supercalifragilistic"), _w(0.1, 0.2, " word"), _w(5.0, 5.05, " ok")]
    track = st.build_track(_transcript(words), 0, 10, SubtitleStyle(max_words_per_cue=5, max_chars_per_line=22), "es")
    assert [c.text for c in track.cues] == ["Supercalifragilistic", "word", "ok"]
    assert track.language == "es"
    # "Supercalifragilistic" is 0.1 s long: extended only up to the next cue start (no overlap)
    assert track.cues[0].end == pytest.approx(0.1)
    assert track.cues[1].end - track.cues[1].start == pytest.approx(0.3)
    assert track.cues[2].end - track.cues[2].start == pytest.approx(0.3)


def test_build_track_max_cue_duration() -> None:
    words = [_w(0, 1.2, " slow"), _w(1.2, 2.4, " speech"), _w(2.4, 3.6, " here")]
    track = st.build_track(_transcript(words), 0, 10, SubtitleStyle(max_words_per_cue=5, max_chars_per_line=40), None)
    assert all(c.end - c.start <= st.MAX_CUE_S + 1e-9 for c in track.cues)
    assert [c.text for c in track.cues] == ["slow speech", "here"]


def test_build_track_segment_without_words_has_no_word_timing() -> None:
    tr = Transcript(model="m", language="en", duration=10,
                    segments=[Segment(id=0, start=1.0, end=2.0, text=" one two", words=[])])
    track = st.build_track(tr, 0, 10, SubtitleStyle(), None)
    assert [c.text for c in track.cues] == ["one two"]
    assert track.cues[0].words == []


# --------------------------------------------------------------------------- retiming
def _track() -> SubtitleTrack:
    return SubtitleTrack(language="en", cues=[
        SubtitleCue(id=1, start=0.5, end=1.5, text="a b", words=[
            SubtitleWord(start=0.5, end=0.9, text="a"), SubtitleWord(start=1.0, end=1.5, text="b")]),
        SubtitleCue(id=2, start=2.2, end=2.8, text="gone", words=[SubtitleWord(start=2.2, end=2.8, text="gone")]),
        SubtitleCue(id=3, start=4.0, end=5.0, text="c d", words=[
            SubtitleWord(start=4.0, end=4.4, text="c"), SubtitleWord(start=4.5, end=5.0, text="d")]),
        SubtitleCue(id=4, start=5.5, end=6.5, text="no words"),
    ])


def test_retime_track_drops_and_shifts() -> None:
    keep = [(0.0, 2.0), (3.5, 7.0)]  # 2.0–3.5 removed (1.5 s)
    out = st.retime_track(_track(), keep)
    assert [c.text for c in out.cues] == ["a b", "c d", "no words"]
    assert [c.id for c in out.cues] == [1, 2, 3]
    assert out.cues[0].start == 0.5 and out.cues[0].end == 1.5
    assert out.cues[1].start == pytest.approx(2.5) and out.cues[1].end == pytest.approx(3.5)
    assert out.cues[1].words[1].start == pytest.approx(3.0)
    assert out.cues[2].start == pytest.approx(4.0) and out.cues[2].end == pytest.approx(5.0)
    assert st.retime_track(_track(), None) == _track()


def test_retime_drops_word_in_removed_gap() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=3, text="x y z", words=[
        SubtitleWord(start=0, end=0.5, text="x"), SubtitleWord(start=1.2, end=1.6, text="y"),
        SubtitleWord(start=2.5, end=3.0, text="z")])])
    out = st.retime_track(track, [(0, 1), (2, 3)])
    assert out.cues[0].text == "x z"
    assert out.cues[0].words[1].start == pytest.approx(1.5)


# --------------------------------------------------------------------------- ASS
def _events(ass: str) -> list[str]:
    return [line for line in ass.splitlines() if line.startswith("Dialogue:")]


def test_ass_golden_bold_pop() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0.0, end=1.0, text="hi {there}", words=[
        SubtitleWord(start=0.0, end=0.3, text="hi"), SubtitleWord(start=0.5, end=1.0, text="{there}")])])
    ass = st.to_ass(track, st.PRESETS["bold_pop"], 1080, 1920)
    assert "PlayResX: 1080\nPlayResY: 1920" in ass
    assert ("Style: Main,Montserrat ExtraBold,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H60000000,0,0,0,0,100,100,0,0,"
            "1,6,2,5,86,86,0,1") in ass
    ev = _events(ass)
    assert ev == [
        "Dialogue: 1,0:00:00.00,0:00:00.50,Main,,0,0,0,,{\\an5\\pos(540,1344)}"
        "{\\c&H15CCFA&}HI{\\c&HFFFFFF&} (THERE)",
        "Dialogue: 1,0:00:00.50,0:00:01.00,Main,,0,0,0,,{\\an5\\pos(540,1344)}"
        "HI {\\c&H15CCFA&}(THERE){\\c&HFFFFFF&}",
    ]


def test_ass_scaled_for_preview_and_safe_zone() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1, text="hello")])
    style = st.PRESETS["clean"].model_copy(update={"position_y": 0.95})
    ass = st.to_ass(track, style, 540, 960)
    assert re.search(r"Style: Main,Inter SemiBold,29,", ass)  # 58 * 0.5
    y = int(re.search(r"\\pos\(270,(\d+)\)", ass).group(1))  # type: ignore[union-attr]
    assert y + 29 * 1.2 / 2 <= 960 * 0.75 + 1  # kept above the bottom 25 %
    top = st.to_ass(track, style.model_copy(update={"position_y": 0.05}), 540, 960)
    y2 = int(re.search(r"\\pos\(270,(\d+)\)", top).group(1))  # type: ignore[union-attr]
    assert y2 - 29 * 1.2 / 2 >= 960 * 0.10 - 1


def test_ass_box_highlight_layers() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1, text="a b", words=[
        SubtitleWord(start=0, end=0.4, text="a"), SubtitleWord(start=0.6, end=1, text="b")])])
    ass = st.to_ass(track, st.PRESETS["karaoke_violet"], 1080, 1920)
    assert "Style: HBox,Poppins ExtraBold,70,&HFF000000,&HFF000000,&H00F65C8B," in ass
    ev = _events(ass)
    assert len(ev) == 4  # (box + text) per word interval
    assert ev[0].startswith("Dialogue: 0,0:00:00.00,0:00:00.60,HBox")
    assert "{\\3a&HFF&}{\\3a&H00&}A{\\3a&HFF&} B" in ev[0]
    assert ev[1].startswith("Dialogue: 1,0:00:00.00,0:00:00.60,Main") and ev[1].endswith("A B")
    assert ev[2].startswith("Dialogue: 0,0:00:00.60,0:00:01.00,HBox")


def test_ass_boxed_preset_uses_borderstyle_3() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1, text="Box me")])
    ass = st.to_ass(track, st.PRESETS["boxed"], 1080, 1920)
    main = next(line for line in ass.splitlines() if line.startswith("Style: Main"))
    fields = main.split(",")
    assert fields[15] == "3"  # BorderStyle
    assert fields[3 + 2] == "&H40131111"  # OutlineColour = box color #111113 at 75 % opacity
    assert _events(ass)[0].endswith("Box me")  # not uppercased


def test_ass_no_highlight_mode_single_event() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1, text="a b", words=[
        SubtitleWord(start=0, end=0.4, text="a"), SubtitleWord(start=0.6, end=1, text="b")])])
    assert len(_events(st.to_ass(track, st.PRESETS["minimal"], 1080, 1920))) == 1


def test_ass_color_and_time() -> None:
    assert st.ass_color("#8B5CF6") == "&H00F65C8B"
    assert st.ass_color("#000000", 255) == "&HFF000000"
    assert st.ass_time(3725.456) == "1:02:05.46"
    with pytest.raises(AppError):
        st.ass_color("violet")


# --------------------------------------------------------------------------- SRT
def test_srt_golden() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0, end=1.25, text="Hello there"),
                                SubtitleCue(id=2, start=61.5, end=3661.001, text="Bye")])
    assert st.to_srt(track) == (
        "1\n00:00:00,000 --> 00:00:01,250\nHello there\n\n"
        "2\n00:01:01,500 --> 01:01:01,001\nBye\n"
    )


# --------------------------------------------------------------------------- translation
class FakeLLM:
    def __init__(self, drop_first: set[int] | None = None, always_drop: set[int] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.drop_first = drop_first or set()
        self.always_drop = always_drop or set()

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], *,
                        images: list[bytes] | None = None, temperature: float = 0.2,
                        token: CancelToken | None = None) -> dict[str, Any]:
        import json
        self.calls.append({"model": model, "user": user, "schema": schema})
        payload = json.loads(user.split("Cues (JSON):\n", 1)[1])
        out = []
        for item in payload:
            if item["id"] in self.always_drop or (len(self.calls) == 1 and item["id"] in self.drop_first):
                continue
            out.append({"id": item["id"], "text": f"[es] {item['text']}"})
        return {"translations": out}


async def test_translate_track_keeps_timing_and_clears_words() -> None:
    llm = FakeLLM(drop_first={2})
    out = await st.translate_track(_track(), "Spanish", llm, "qwen", token=CancelToken())
    assert [c.text for c in out.cues] == ["[es] a b", "[es] gone", "[es] c d", "[es] no words"]
    assert [(c.start, c.end) for c in out.cues] == [(c.start, c.end) for c in _track().cues]
    assert all(c.words == [] for c in out.cues)
    assert out.language == "Spanish" and out.translated_from == "en"
    assert len(llm.calls) == 2  # retry asked only for the missing cue
    assert '"id": 2' in llm.calls[1]["user"] and '"id": 1' not in llm.calls[1]["user"]
    assert "translations" in llm.calls[0]["schema"]["properties"]


async def test_translate_track_batches() -> None:
    cues = [SubtitleCue(id=i, start=i, end=i + 0.5, text=f"c{i}") for i in range(1, 96)]
    llm = FakeLLM()
    out = await st.translate_track(SubtitleTrack(cues=cues), "fr", llm, "m")
    assert len(llm.calls) == 3 and len(out.cues) == 95


async def test_translate_track_missing_raises() -> None:
    with pytest.raises(AppError) as ei:
        await st.translate_track(_track(), "Spanish", FakeLLM(always_drop={3}), "m")
    assert ei.value.code == ErrorCode.LLM_BAD_RESPONSE
    assert ei.value.details["missing_ids"] == [3]


async def test_translate_track_cancelled() -> None:
    tok = CancelToken()
    tok.cancel()
    with pytest.raises(AppError) as ei:
        await st.translate_track(_track(), "Spanish", FakeLLM(), "m", token=tok)
    assert ei.value.code == ErrorCode.CANCELLED
