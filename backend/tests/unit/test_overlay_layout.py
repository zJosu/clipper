"""Text overlays (ARCHITECTURE §16.5): font metric table, line wrapping (shared fixture consumed by
frontend/src/lib/overlay-layout.ts), ASS output, multi-segment subtitle cues.

Regenerate the fixture with ``REGEN_OVERLAY_WRAP=1 uv run pytest tests/unit/test_overlay_layout.py``.
"""

from __future__ import annotations

import json
import os
import re
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config import get_settings
from app.schemas.analysis import Segment, Transcript, Word
from app.schemas.composition import ClipSegment, OverlayStyle, TextOverlay
from app.schemas.editing import SubtitleCue, SubtitleTrack, SubtitleWord
from app.services import subtitles as st

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "overlay_wrap_cases.json"


# --------------------------------------------------------------------------- font metrics from the TTF files
def _ttf_advance(path: Path) -> Callable[[str], float]:
    """Advance width of a character as a fraction of usWinAscent + usWinDescent (minimal cmap-4/hmtx reader)."""
    data = path.read_bytes()
    num = struct.unpack(">H", data[4:6])[0]
    tables: dict[str, int] = {}
    for i in range(num):
        tag, _cs, off, _ln = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
        tables[tag.decode()] = off
    nhm = struct.unpack(">H", data[tables["hhea"] + 34: tables["hhea"] + 36])[0]
    win_a, win_d = struct.unpack(">HH", data[tables["OS/2"] + 74: tables["OS/2"] + 78])
    hmtx = tables["hmtx"]
    adv = [struct.unpack(">H", data[hmtx + 4 * i: hmtx + 4 * i + 2])[0] for i in range(nhm)]
    coff = tables["cmap"]
    cmap: dict[int, int] = {}
    for i in range(struct.unpack(">H", data[coff + 2: coff + 4])[0]):
        pid, _eid, so = struct.unpack(">HHI", data[coff + 4 + 8 * i: coff + 12 + 8 * i])
        sub = coff + so
        if struct.unpack(">H", data[sub: sub + 2])[0] != 4 or pid not in (0, 3):
            continue
        segx2 = struct.unpack(">H", data[sub + 6: sub + 8])[0]
        sc = segx2 // 2
        ends = struct.unpack(f">{sc}H", data[sub + 14: sub + 14 + segx2])
        starts = struct.unpack(f">{sc}H", data[sub + 16 + segx2: sub + 16 + 2 * segx2])
        deltas = struct.unpack(f">{sc}h", data[sub + 16 + 2 * segx2: sub + 16 + 3 * segx2])
        ro = sub + 16 + 3 * segx2
        offs = struct.unpack(f">{sc}H", data[ro: ro + segx2])
        for k in range(sc):
            for c in range(starts[k], min(ends[k], 0x7F) + 1):
                if offs[k] == 0:
                    g = (c + deltas[k]) & 0xFFFF
                else:
                    a = ro + 2 * k + offs[k] + 2 * (c - starts[k])
                    g = struct.unpack(">H", data[a: a + 2])[0]
                    g = (g + deltas[k]) & 0xFFFF if g else 0
                cmap.setdefault(c, g)
        break
    return lambda ch: adv[min(cmap.get(ord(ch), 0), nhm - 1)] / (win_a + win_d)


_FREQ = {"e": 12.7, "t": 9.06, "a": 8.17, "o": 7.51, "i": 6.97, "n": 6.75, "s": 6.33, "h": 6.09, "r": 5.99,
         "d": 4.25, "l": 4.03, "c": 2.78, "u": 2.76, "m": 2.41, "w": 2.36, "f": 2.23, "g": 2.02, "y": 1.97,
         "p": 1.93, "b": 1.29, "v": 0.98, "k": 0.77, "j": 0.15, "x": 0.15, "q": 0.1, "z": 0.07}
_WEIGHTS = {"Regular": 400, "Medium": 500, "SemiBold": 600, "Bold": 700, "ExtraBold": 800, "Black": 900}
_FAMILIES = {"Anton": "Anton", "BebasNeue": "Bebas Neue", "Inter": "Inter", "Montserrat": "Montserrat",
             "Poppins": "Poppins"}


def test_metric_table_matches_font_files() -> None:
    fonts = Path(get_settings().fonts_dir)
    measured: dict[str, dict[int, dict[str, float]]] = {}
    for f in sorted(fonts.glob("*.ttf")):
        if "[" in f.name:
            continue
        fam, wname = f.stem.rsplit("-", 1)
        w = _ttf_advance(f)
        tot = sum(_FREQ.values())
        row = {
            "space": w(" "),
            "upper": sum(w(c.upper()) * v for c, v in _FREQ.items()) / tot,
            "lower": sum(w(c) * v for c, v in _FREQ.items()) / tot,
            "digit": sum(w(str(i)) for i in range(10)) / 10,
            "punct": sum(w(c) for c in ".,!?'\"-:;()") / 11,
        }
        measured.setdefault(_FAMILIES[fam], {})[_WEIGHTS[wname]] = {k: round(v, 4) for k, v in row.items()}
    assert measured == st.OVERLAY_FONT_METRICS


# --------------------------------------------------------------------------- wrap fixture
WRAP_SCENARIOS: list[tuple[str, str, dict[str, Any], int]] = [
    ("hook_short", "Wait for it", {"preset": "hook_bold"}, 1080),
    ("hook_wraps", "This is the moment everything changed forever", {"preset": "hook_bold"}, 1080),
    ("hook_preview_size", "This is the moment everything changed forever", {"preset": "hook_bold"}, 540),
    ("accent_words", "The *secret* nobody tells you about *rendering*", {"preset": "hook_bold"}, 1080),
    ("accent_span_two_words", "Watch *the ending* closely", {"preset": "hook_box"}, 1080),
    ("unbalanced_asterisk", "5 * 3 = *fifteen*", {"preset": "label"}, 1080),
    ("explicit_newline", "First line\nSecond line that is a bit longer", {"preset": "outline"}, 1080),
    ("long_word_alone", "Supercalifragilisticexpialidocious words", {"preset": "hook_bold", "font_size": 120}, 1080),
    ("lowercase_inter", "a calm sentence written in lowercase letters only", {"preset": "minimal"}, 1080),
    ("digits_and_punct", "Top 10 tips (2026): #3 is wild!", {"preset": "news"}, 1080),
    ("narrow_width", "Short but narrow box here", {"preset": "label", "max_width": 0.3}, 1080),
    ("bebas", "BIG BOLD TITLE THAT KEEPS GOING", {"preset": "hook_bold", "font_family": "Bebas Neue",
                                               "font_weight": 400, "font_size": 130}, 1080),
    ("poppins_weight_snap", "Poppins snaps to the nearest weight", {"preset": "label", "font_family": "Poppins",
                                                                     "font_weight": 650}, 1080),
    ("unknown_family_fallback", "Fallback metrics for unknown fonts", {"preset": "label",
                                                                       "font_family": "Comic Sans"}, 1080),
    ("accents_unicode", "Él dijo: «¡qué bárbaro!»", {"preset": "hook_bold"}, 1080),
    ("multiple_spaces", "  spaced    out   words  ", {"preset": "minimal"}, 720),
    ("square_frame", "Square frame text wraps differently here", {"preset": "hook_bold"}, 1080),
    ("tiny_font_min_size", "tiny", {"preset": "minimal", "font_size": 16}, 360),
]


def _style(raw: dict[str, Any]) -> OverlayStyle:
    base = st.OVERLAY_PRESETS[raw["preset"]]
    return base.model_copy(update={k: v for k, v in raw.items() if k != "preset"})


def _compute_fixture() -> dict[str, Any]:
    cases = []
    for name, text, raw, width in WRAP_SCENARIOS:
        style = _style(raw)
        lay = st.layout_overlay(text, style, width)
        cases.append({
            "name": name, "text": text, "width": width,
            "style": {"font_family": style.font_family, "font_weight": style.font_weight,
                      "font_size": style.font_size, "uppercase": style.uppercase, "max_width": style.max_width},
            "expected": {
                "font_size": lay.font_size,
                "max_width": round(lay.max_width, 4),
                "lines": [ln.text for ln in lay.lines],
                "accents": ["".join("1" if a else "0" for _, a in ln.chars) for ln in lay.lines],
                "line_widths": [round(ln.width, 4) for ln in lay.lines],
            },
        })
    return {
        "version": 1,
        "notes": (
            "Generated by backend/tests/unit/test_overlay_layout.py (REGEN_OVERLAY_WRAP=1) from "
            "app/services/subtitles.py layout_overlay. size = max(8, floor(font_size*W/1080 + 0.5)); "
            "metrics[family][weight] = advance / (usWinAscent+usWinDescent) per class; family matched ignoring "
            "spaces/case (unknown -> 'Inter'); weight = nearest (ties -> heavier). Class by Unicode category: "
            "Zs or tab -> space, Nd -> digit, Lu/Lt -> upper, other L* -> lower, anything else -> punct. "
            "Text: uppercase first when style.uppercase; *accent* runs (regex \\*([^\\s*](?:[^*\\n]*[^\\s*])?)\\*) "
            "lose their markers; "
            "paragraphs split on \\n; words = runs of non-whitespace; greedy: a word joins the line when "
            "line + space + word <= max_width*W, else starts a new line (a too-long word stays alone). "
            "width(text) = sum(metric[class(ch)]) * size. accents: one flag per character of each line "
            "(the joining space is accented only when both neighbours are)."
        ),
        "metrics": {fam: {str(w): row for w, row in table.items()} for fam, table in
                    st.OVERLAY_FONT_METRICS.items()},
        "fallback_family": st.METRIC_FALLBACK_FAMILY,
        "cases": cases,
    }


def test_overlay_wrap_fixture_matches_implementation() -> None:
    computed = _compute_fixture()
    if os.environ.get("REGEN_OVERLAY_WRAP") == "1" or not FIXTURE.exists():
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(computed, indent=2, ensure_ascii=False) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert stored == json.loads(json.dumps(computed))
    assert len(stored["cases"]) >= 15


def test_layout_rules() -> None:
    style = st.OVERLAY_PRESETS["hook_bold"]
    lay = st.layout_overlay("This is the moment everything changed forever", style, 1080)
    assert len(lay.lines) >= 2
    assert all(ln.width <= lay.max_width for ln in lay.lines)
    assert lay.font_size == 84 and lay.block_height == 84 * len(lay.lines)
    long = st.layout_overlay("Supercalifragilisticexpialidocious", style.model_copy(update={"font_size": 200}), 1080)
    assert len(long.lines) == 1 and long.lines[0].width > long.max_width  # never broken inside a word
    acc = st.layout_overlay("a *b c* d", style, 1080)
    assert acc.lines[0].text == "A B C D"
    assert [a for _, a in acc.lines[0].chars] == [False, False, True, True, True, False, False]
    assert st.parse_accents("x * y *z*") == [("x * y ", False), ("z", True)]
    assert st.char_class("É") == "upper" and st.char_class("ñ") == "lower" and st.char_class("7") == "digit"
    assert st.char_class("«") == "punct" and st.char_class(" ") == "space"
    assert st.font_metrics("bebas neue", 900) == st.OVERLAY_FONT_METRICS["Bebas Neue"][400]
    assert st.font_metrics("Montserrat", 850) == st.OVERLAY_FONT_METRICS["Montserrat"][900]  # tie → heavier


# --------------------------------------------------------------------------- ASS
def _ov(**kw: Any) -> TextOverlay:
    base: dict[str, Any] = dict(id="o1", kind="hook", text="Hello *world*", start=0, end=3, x=0.5, y=0.2,
                                style=st.OVERLAY_PRESETS["hook_bold"], animation="none")
    base.update(kw)
    return TextOverlay(**base)


def _dialogues(ass: str) -> list[str]:
    return [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]


def test_overlay_ass_golden_static() -> None:
    ass = st.to_ass(None, st.PRESETS["bold_pop"], [_ov()], 1080, 1920)
    assert "; Generated by Clipper" in ass
    assert "Style: Ov1,Montserrat Black,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H60000000,0,0,0,0,100,100,0,0,1,6,3,5,0,0,0,1" in ass
    assert _dialogues(ass) == [
        "Dialogue: 11,0:00:00.00,0:00:03.00,Ov1,,0,0,0,,{\\an5\\q2\\pos(540,384)}HELLO {\\c&H15CCFA&}WORLD"
    ]
    assert "Style: Main" not in ass  # no subtitle track → no subtitle style


def test_overlay_ass_animations() -> None:
    pop = _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [_ov(animation="pop")], 1080, 1920))[0]
    assert "\\fad(150,150)\\fscx70\\fscy70\\t(0,150,\\fscx100\\fscy100)" in pop
    fade = _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [_ov(animation="fade", end=0.3)], 1080, 1920))[0]
    assert "\\fad(150,150)" in fade  # clamped to half the duration
    slide = _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [_ov(animation="slide_up")], 540, 960))[0]
    assert "\\move(270,212,270,192,0,250)\\fad(250,200)" in slide and "\\pos(" not in slide
    tw = _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [_ov(animation="typewriter", text="ab cd")],
                              1080, 1920))[0]
    reveals = re.findall(r"\\t\((\d+),(\d+),\\1a&H00&\\3a&H00&\\4a&H60&\)", tw)
    assert [int(a) for a, _ in reveals] == [0, 75, 150, 225]  # 4 visible chars over 300 ms (minimum)
    assert tw.count("\\1a&HFF&\\3a&HFF&\\4a&HFF&") == 4


def test_overlay_ass_box_and_alignment() -> None:
    news = _ov(style=st.OVERLAY_PRESETS["news"], text="Breaking news", x=0.5, y=0.8)
    ass = st.to_ass(None, st.PRESETS["bold_pop"], [news], 1080, 1920)
    lay = st.layout_overlay("Breaking news", st.OVERLAY_PRESETS["news"], 1080)
    x = round(540 - lay.block_width / 2)
    assert f"{{\\an4\\q2\\pos({x},1536)}}BREAKING NEWS" in _dialogues(ass)[0]
    style_line = next(ln for ln in ass.splitlines() if ln.startswith("Style: Ov1"))
    assert ",3,9.72,0,5," in style_line  # opaque box, padding = 0.18·size
    assert ",&H0D1C1CB9," in style_line  # box colour #B91C1C at 95 % opacity
    right = _ov(style=st.OVERLAY_PRESETS["label"].model_copy(update={"align": "right"}))
    assert "\\an6" in _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [right], 1080, 1920))[0]
    esc = _dialogues(st.to_ass(None, st.PRESETS["bold_pop"], [_ov(text="a{b}\\c")], 1080, 1920))[0]
    assert esc.endswith("A(B)/C")


def test_combined_ass_subtitles_and_overlays_signatures() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0.5, end=1.5, text="hi there", words=[
        SubtitleWord(start=0.5, end=0.9, text="hi"), SubtitleWord(start=1.0, end=1.5, text="there")])])
    style = st.PRESETS["bold_pop"]
    ovs = [_ov(start=2, end=4, id="b"), _ov(start=0, end=1, id="a", text="first")]
    v2 = st.to_ass(track, style, ovs, 1080, 1920)
    kw = st.to_ass(track, style, 1080, 1920, overlays=ovs)
    assert v2 == kw == st.compose_ass(track, style, ovs, 1080, 1920)
    ev = _dialogues(v2)
    assert sum(1 for e in ev if ",Main," in e) == 2
    ov_events = [e for e in ev if ",Ov" in e]
    assert ov_events[0].startswith("Dialogue: 11,0:00:00.00,0:00:01.00,Ov1") and "FIRST" in ov_events[0]
    assert ov_events[1].startswith("Dialogue: 12,0:00:02.00,0:00:04.00,Ov2")
    # v1 call form unchanged
    assert st.to_ass(track, style, 1080, 1920) == st.to_ass(track, style, None, 1080, 1920)
    with pytest.raises(TypeError):
        st.to_ass(track, style, ovs)


# --------------------------------------------------------------------------- multi-segment cues
def _transcript() -> Transcript:
    words = [Word(start=10 + i * 0.5, end=10 + i * 0.5 + 0.4, text=f"w{i}") for i in range(20)]
    return Transcript(model="test", language="en", duration=60, segments=[
        Segment(id=0, start=10, end=20, text=" ".join(w.text for w in words), words=words)])


def test_build_track_for_segments_never_spans_cuts() -> None:
    segs = [ClipSegment(id="a", start=10, end=12.2), ClipSegment(id="b", start=15, end=17)]
    track = st.build_track_for_segments(_transcript(), segs, st.PRESETS["bold_pop"], None)
    assert track.language == "en"
    assert [c.id for c in track.cues] == list(range(1, len(track.cues) + 1))
    cut = 2.2
    for c in track.cues:
        assert c.end <= cut + 1e-9 or c.start >= cut - 1e-9  # never across the cut
        assert all(c.start - 1e-9 <= w.start <= w.end <= c.end + 1e-9 for w in c.words)
    second = [c for c in track.cues if c.start >= cut - 1e-9]
    assert second[0].words[0].text == "w10" and second[0].words[0].start == pytest.approx(2.2)
    assert track.cues[-1].end <= 4.2 + 1e-9
    reordered = st.build_track_for_segments(_transcript(), list(reversed(segs)), st.PRESETS["bold_pop"], "en")
    assert reordered.cues[0].words[0].text == "w10" and reordered.cues[0].start == 0


def test_shift_track() -> None:
    track = SubtitleTrack(cues=[SubtitleCue(id=1, start=0.5, end=1.5, text="x", words=[
        SubtitleWord(start=0.5, end=1.5, text="x")])])
    out = st.shift_track(track, 2.0)
    assert (out.cues[0].start, out.cues[0].end, out.cues[0].words[0].start) == (2.5, 3.5, 2.5)
    assert st.shift_track(track, 0) == track
