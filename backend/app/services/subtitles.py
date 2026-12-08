"""Subtitles and on-screen texts: cue building from word timestamps (also for multi-segment clips), presets,
ASS (per-word highlight + text overlays, ARCHITECTURE §16.5) / SRT writers, retiming for silence removal and LLM
translation.

Burned subtitles are rendered by libass with ``fontsdir`` = ``Settings.fonts_dir``. libass cannot pick weights
inside variable fonts, so we reference STATIC font files through their legacy family names
(``"Montserrat ExtraBold"``, ``"Inter SemiBold"``…), see :func:`resolve_ass_font`.
"""

from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, overload

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.logging_setup import ctx
from app.schemas.analysis import Transcript, Word
from app.schemas.composition import ClipSegment, OverlayStyle, TextOverlay
from app.schemas.editing import RenderSegment, SubtitleCue, SubtitleStyle, SubtitleTrack, SubtitleWord

log = logging.getLogger(__name__)

MIN_CUE_S = 0.3
MAX_CUE_S = 2.5
PAUSE_BREAK_S = 0.5
SAFE_TOP = 0.10  # fraction of height kept free at the top (platform UI)
SAFE_BOTTOM = 0.25  # fraction of height kept free at the bottom
SIDE_MARGIN = 0.08  # left/right wrap margins (fraction of width)
LINE_HEIGHT = 1.2
_SENTENCE_END = re.compile(r"[.!?…。！？]+[\"')\]»”’]*$")

# --------------------------------------------------------------------------- presets
PRESETS: dict[str, SubtitleStyle] = {
    "bold_pop": SubtitleStyle(
        preset="bold_pop", font_family="Montserrat", font_weight=800, font_size=72, uppercase=True,
        text_color="#FFFFFF", highlight_color="#FACC15", highlight_mode="color",
        outline_color="#000000", outline_width=6.0, shadow_color="#000000", shadow_depth=2.0,
        box_color=None, box_opacity=0.6, position_y=0.70, max_words_per_cue=3, max_chars_per_line=22,
    ),
    "clean": SubtitleStyle(
        preset="clean", font_family="Inter", font_weight=600, font_size=58, uppercase=False,
        text_color="#FFFFFF", highlight_color="#FFFFFF", highlight_mode="none",
        outline_color="#000000", outline_width=3.0, shadow_color="#000000", shadow_depth=1.5,
        box_color=None, box_opacity=0.6, position_y=0.72, max_words_per_cue=6, max_chars_per_line=30,
    ),
    "karaoke_violet": SubtitleStyle(
        preset="karaoke_violet", font_family="Poppins", font_weight=800, font_size=70, uppercase=True,
        text_color="#FFFFFF", highlight_color="#8B5CF6", highlight_mode="box",
        outline_color="#000000", outline_width=5.0, shadow_color="#000000", shadow_depth=0.0,
        box_color=None, box_opacity=1.0, position_y=0.68, max_words_per_cue=4, max_chars_per_line=24,
    ),
    "boxed": SubtitleStyle(
        preset="boxed", font_family="Montserrat", font_weight=700, font_size=60, uppercase=False,
        text_color="#FFFFFF", highlight_color="#FACC15", highlight_mode="color",
        outline_color="#000000", outline_width=0.0, shadow_color="#000000", shadow_depth=0.0,
        box_color="#111113", box_opacity=0.75, position_y=0.72, max_words_per_cue=5, max_chars_per_line=26,
    ),
    "minimal": SubtitleStyle(
        preset="minimal", font_family="Inter", font_weight=500, font_size=48, uppercase=False,
        text_color="#FFFFFF", highlight_color="#FFFFFF", highlight_mode="none",
        outline_color="#000000", outline_width=2.0, shadow_color="#000000", shadow_depth=0.0,
        box_color=None, box_opacity=0.6, position_y=0.80, max_words_per_cue=7, max_chars_per_line=34,
    ),
}

FONT_FAMILIES: tuple[str, ...] = ("Montserrat", "Inter", "Poppins", "Bebas Neue", "Anton")

_WEIGHT_NAMES: dict[int, str] = {
    100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
    600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black",
}


# --------------------------------------------------------------------------- fonts
@dataclass(frozen=True)
class AssFont:
    fontname: str  # family name libass matches
    bold: int  # ASS Bold field (-1 = bold, 0 = regular)
    weight: int  # weight actually used
    file: str | None  # static file backing it (None → libass will fall back to a system font)


@lru_cache(maxsize=8)
def _static_weights(fonts_dir: str) -> dict[str, dict[int, str]]:
    out: dict[str, dict[int, str]] = {}
    d = Path(fonts_dir)
    if not d.is_dir():
        return out
    by_name = {v: k for k, v in _WEIGHT_NAMES.items()}
    for f in d.iterdir():
        if f.suffix.lower() not in (".ttf", ".otf") or "[" in f.name:  # skip variable fonts
            continue
        stem = f.stem
        if "-" not in stem:
            continue
        fam_compact, wname = stem.rsplit("-", 1)
        if wname not in by_name:
            continue
        out.setdefault(fam_compact.lower(), {})[by_name[wname]] = f.name
    return out


def resolve_ass_font(family: str, weight: int, fonts_dir: Path | str | None = None) -> AssFont:
    """Pick the closest available STATIC weight of ``family`` and the name libass needs to select it."""
    fdir = str(fonts_dir or get_settings().fonts_dir)
    weights = _static_weights(fdir).get(family.replace(" ", "").lower(), {})
    if not weights:
        return AssFont(fontname=family, bold=-1 if weight >= 600 else 0, weight=weight, file=None)
    w = min(weights, key=lambda k: (abs(k - weight), -k))
    if w == 400:
        return AssFont(family, 0, 400, weights[w])
    if w == 700:
        return AssFont(family, -1, 700, weights[w])
    return AssFont(f"{family} {_WEIGHT_NAMES[w]}", 0, w, weights[w])


# --------------------------------------------------------------------------- cue building
def _clean_word(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _segment_words(seg_words: Sequence[Word], seg_start: float, seg_end: float, seg_text: str) -> tuple[list[Word], bool]:
    """Words of a segment. If Whisper gave none, split the segment text proportionally to character length
    (``estimated=True`` → those cues will not carry per-word timing)."""
    if seg_words:
        return list(seg_words), False
    tokens = seg_text.split()
    if not tokens or seg_end <= seg_start:
        return [], True
    total = sum(len(t) for t in tokens)
    out: list[Word] = []
    t = seg_start
    for tok in tokens:
        d = (seg_end - seg_start) * len(tok) / total
        out.append(Word(start=t, end=t + d, text=tok))
        t += d
    return out, True


def build_track(transcript: Transcript, start: float, end: float, style: SubtitleStyle,
                language: str | None) -> SubtitleTrack:
    """Group the transcript words inside [start, end] into short cues with clip-relative times."""
    if end <= start:
        raise AppError(ErrorCode.VALIDATION, f"Invalid subtitle range {start}–{end}")
    duration = end - start
    items: list[tuple[float, float, str, bool]] = []  # (start, end, text, estimated) clip-relative
    for seg in transcript.segments:
        if seg.end < start or seg.start > end:
            continue
        words, estimated = _segment_words(seg.words, seg.start, seg.end, seg.text)
        for w in words:
            text = _clean_word(w.text)
            if not text:
                continue
            mid = (w.start + w.end) / 2
            if not (start <= mid <= end):
                continue
            ws = min(max(w.start - start, 0.0), duration)
            we = min(max(w.end - start, ws), duration)
            items.append((ws, we, text, estimated))
    items.sort(key=lambda it: it[0])

    groups: list[list[tuple[float, float, str, bool]]] = []
    cur: list[tuple[float, float, str, bool]] = []
    for it in items:
        if cur:
            prev = cur[-1]
            text_len = len(" ".join(x[2] for x in cur)) + 1 + len(it[2])
            if (
                len(cur) >= style.max_words_per_cue
                or text_len > style.max_chars_per_line
                or it[0] - prev[1] >= PAUSE_BREAK_S
                or _SENTENCE_END.search(prev[2]) is not None
                or it[1] - cur[0][0] > MAX_CUE_S
                or it[3] != prev[3]
            ):
                groups.append(cur)
                cur = []
        cur.append(it)
    if cur:
        groups.append(cur)

    cues: list[SubtitleCue] = []
    for i, g in enumerate(groups):
        c_start = g[0][0]
        c_end = max(x[1] for x in g)
        next_start = groups[i + 1][0][0] if i + 1 < len(groups) else duration
        if c_end - c_start < MIN_CUE_S:
            c_end = min(c_start + MIN_CUE_S, max(next_start, c_end), duration)
        c_end = min(c_end, c_start + MAX_CUE_S)
        if c_end <= c_start:  # degenerate (zero-length word at the very end of the clip)
            c_end = c_start + 0.01
        estimated = g[0][3]
        cue_words: list[SubtitleWord] = [] if estimated else [
            SubtitleWord(start=_r(w[0]), end=_r(min(max(w[1], w[0]), c_end)), text=w[2]) for w in g
        ]
        cues.append(SubtitleCue(id=len(cues) + 1, start=_r(c_start), end=_r(max(c_end, c_start + 0.01)),
                                text=" ".join(w[2] for w in g), words=cue_words))
    return SubtitleTrack(language=language or transcript.language, cues=cues)


def _r(v: float) -> float:
    return round(v, 3)


def build_track_for_segments(transcript: Transcript, segments: Sequence[ClipSegment | RenderSegment],
                             style: SubtitleStyle, language: str | None) -> SubtitleTrack:
    """Cues of a multi-segment clip in OUTPUT time (§16.1): each segment's words (work time) are grouped on their
    own and shifted by the segment's output offset, so a cue never spans a cut."""
    if not segments:
        raise AppError(ErrorCode.VALIDATION, "A clip needs at least one segment")
    cues: list[SubtitleCue] = []
    offset = 0.0
    lang = language or transcript.language
    for seg in segments:
        part = build_track(transcript, seg.start, seg.end, style, lang)
        for c in part.cues:
            cues.append(SubtitleCue(
                id=len(cues) + 1, start=_r(c.start + offset), end=_r(c.end + offset), text=c.text,
                words=[SubtitleWord(start=_r(w.start + offset), end=_r(w.end + offset), text=w.text)
                       for w in c.words],
            ))
        offset += seg.end - seg.start
    return SubtitleTrack(language=lang, cues=cues)


def shift_track(track: SubtitleTrack, offset: float) -> SubtitleTrack:
    """Track delayed by ``offset`` seconds (e.g. sidecar subtitles of an export that starts with an intro)."""
    if abs(offset) < 1e-9:
        return track.model_copy(deep=True)
    cues = [c.model_copy(update={
        "start": _r(max(0.0, c.start + offset)), "end": _r(max(0.01, c.end + offset)),
        "words": [w.model_copy(update={"start": _r(w.start + offset), "end": _r(w.end + offset)}) for w in c.words],
    }) for c in track.cues]
    return track.model_copy(update={"cues": cues})


# --------------------------------------------------------------------------- retiming (silence removal)
def _map_time(t: float, segs: Sequence[tuple[float, float]], offsets: Sequence[float]) -> float | None:
    for (a, b), off in zip(segs, offsets, strict=True):
        if a - 1e-6 <= t <= b + 1e-6:
            return off + min(max(t, a), b) - a
    return None


def retime_track(track: SubtitleTrack, keep_segments: list[tuple[float, float]] | None) -> SubtitleTrack:
    """Map a clip-relative track onto the timeline left after removing everything outside ``keep_segments``."""
    if not keep_segments:
        return track.model_copy(deep=True)
    segs = sorted((a, b) for a, b in keep_segments if b > a)
    offsets: list[float] = []
    acc = 0.0
    for a, b in segs:
        offsets.append(acc)
        acc += b - a

    def seg_of(t: float) -> int | None:
        for i, (a, b) in enumerate(segs):
            if a - 1e-6 <= t <= b + 1e-6:
                return i
        return None

    out: list[SubtitleCue] = []
    for cue in track.cues:
        if cue.words:
            words: list[SubtitleWord] = []
            for w in cue.words:
                i = seg_of((w.start + w.end) / 2)
                if i is None:
                    continue  # word fell inside a removed silence
                a, b = segs[i]
                ns = offsets[i] + min(max(w.start, a), b) - a
                ne = offsets[i] + min(max(w.end, a), b) - a
                words.append(SubtitleWord(start=_r(ns), end=_r(max(ne, ns)), text=w.text))
            if not words:
                continue
            start, end = words[0].start, max(w.end for w in words)
            text = " ".join(w.text for w in words)
        else:
            overl = [i for i, (a, b) in enumerate(segs) if b > cue.start and a < cue.end]
            if not overl:
                continue
            s_i, e_i = overl[0], overl[-1]
            start = offsets[s_i] + max(cue.start, segs[s_i][0]) - segs[s_i][0]
            end = offsets[e_i] + min(cue.end, segs[e_i][1]) - segs[e_i][0]
            words, text = [], cue.text
        out.append(SubtitleCue(id=len(out) + 1, start=_r(start), end=_r(end), text=text, words=words))
    # enforce min duration without overlapping the next cue
    for i, c in enumerate(out):
        limit = out[i + 1].start if i + 1 < len(out) else acc
        end = c.end
        if end - c.start < MIN_CUE_S:
            end = min(c.start + MIN_CUE_S, max(limit, end))
        end = max(end, c.start + 0.01)
        out[i] = c.model_copy(update={"end": _r(end)})
    return SubtitleTrack(language=track.language, translated_from=track.translated_from, edited=track.edited,
                         cues=out)


# --------------------------------------------------------------------------- ASS
def _hex_rgb(color: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", color.strip())
    if not m:
        raise AppError(ErrorCode.VALIDATION, f"Invalid color '{color}' (expected #RRGGBB)")
    v = m.group(1)
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def ass_color(color: str, alpha: int = 0) -> str:
    """``#RRGGBB`` + alpha (0 opaque … 255 transparent) → ``&HAABBGGRR``."""
    r, g, b = _hex_rgb(color)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _inline_color(color: str) -> str:
    r, g, b = _hex_rgb(color)
    return f"&H{b:02X}{g:02X}{r:02X}&"


def ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def _fmt(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s or "0"


def _cue_lines(text: str, max_chars: int) -> int:
    return max(1, math.ceil(len(text) / max(1, max_chars)))


_STYLE_FIELDS = ("Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
                 "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                 "Alignment, MarginL, MarginR, MarginV, Encoding")


def _subtitle_parts(track: SubtitleTrack | None, style: SubtitleStyle, width: int, height: int,
                    fonts_dir: Path | str | None) -> tuple[list[str], list[str]]:
    """(style lines, dialogue lines) of the subtitle track."""
    if track is None or not track.cues:
        return [], []
    k = width / 1080
    font = resolve_ass_font(style.font_family, style.font_weight, fonts_dir)
    size = max(8, round(style.font_size * k))
    outline = style.outline_width * k
    shadow = style.shadow_depth * k
    primary = ass_color(style.text_color)
    outline_c = ass_color(style.outline_color)
    shadow_c = ass_color(style.shadow_color, 0x60)
    margin_lr = round(width * SIDE_MARGIN)
    box_pad = max(2.0, size * 0.18)

    base_border, base_outline, base_outline_c, base_back = 1, outline, outline_c, shadow_c
    if style.box_color:
        # BorderStyle 3: opaque box drawn with OutlineColour, padding = Outline
        base_border, base_outline = 3, box_pad
        base_outline_c = ass_color(style.box_color, round((1 - style.box_opacity) * 255))
        base_back = ass_color(style.box_color, 255)
        shadow = 0.0

    def style_line(name: str, prim: str, border: int, outl: float, outl_c: str, back: str, shd: float) -> str:
        return (f"Style: {name},{font.fontname},{size},{prim},{prim},{outl_c},{back},{font.bold},0,0,0,100,100,0,0,"
                f"{border},{_fmt(outl)},{_fmt(shd)},5,{margin_lr},{margin_lr},0,1")

    styles = [style_line("Main", primary, base_border, base_outline, base_outline_c, base_back, shadow)]
    if style.highlight_mode == "box":
        hl = ass_color(style.highlight_color)
        styles.append(style_line("HBox", ass_color("#000000", 255), 3, box_pad, hl, ass_color("#000000", 255), 0))

    lines_max = 1
    for cue in track.cues:
        lines_max = max(lines_max, _cue_lines(cue.text, style.max_chars_per_line))
    block_h = lines_max * size * LINE_HEIGHT + 2 * (base_outline if style.box_color else outline)
    y = style.position_y * height
    y = min(max(y, height * SAFE_TOP + block_h / 2), height * (1 - SAFE_BOTTOM) - block_h / 2)
    pos = f"\\an5\\pos({round(width / 2)},{round(y)})"

    events: list[str] = []

    def ev(layer: int, a: float, b: float, sty: str, text: str) -> None:
        events.append(f"Dialogue: {layer},{ass_time(a)},{ass_time(b)},{sty},,0,0,0,,{{{pos}}}{text}")

    def disp(t: str) -> str:
        return _escape_ass(t.upper() if style.uppercase else t)

    hi_c = _inline_color(style.highlight_color)
    base_c = _inline_color(style.text_color)
    for cue in track.cues:
        words = [w for w in cue.words if w.text.strip()]
        if style.highlight_mode == "none" or not words:
            ev(1, cue.start, cue.end, "Main", disp(cue.text))
            continue
        # one event per word interval; gaps keep the previous word highlighted. Interval boundaries are rounded
        # once to centiseconds so consecutive events tile exactly.
        bounds = [cue.start] + [max(cue.start, min(w.start, cue.end)) for w in words[1:]] + [cue.end]
        for i in range(len(words)):
            a, b = bounds[i], bounds[i + 1]
            if round(b * 100) <= round(a * 100):
                continue
            if style.highlight_mode == "color":
                parts = [f"{{\\c{hi_c}}}{disp(w.text)}{{\\c{base_c}}}" if j == i else disp(w.text)
                         for j, w in enumerate(words)]
                ev(1, a, b, "Main", " ".join(parts))
            else:  # box: highlight box behind the active word (layer 0) under the normal text (layer 1)
                parts = [f"{{\\3a&H00&}}{disp(w.text)}{{\\3a&HFF&}}" if j == i else disp(w.text)
                         for j, w in enumerate(words)]
                ev(0, a, b, "HBox", "{\\3a&HFF&}" + " ".join(parts))
                ev(1, a, b, "Main", " ".join(disp(w.text) for w in words))

    return styles, events


# --------------------------------------------------------------------------- text overlays (§16.5)
OVERLAY_PRESETS: dict[str, OverlayStyle] = {
    "hook_bold": OverlayStyle(
        preset="hook_bold", font_family="Montserrat", font_weight=900, font_size=84, uppercase=True,
        text_color="#FFFFFF", outline_color="#000000", outline_width=6.0, shadow_depth=3.0, box_color=None,
        box_opacity=0.85, accent_color="#FACC15", max_width=0.86, align="center",
    ),
    "hook_box": OverlayStyle(
        preset="hook_box", font_family="Montserrat", font_weight=800, font_size=72, uppercase=True,
        text_color="#111113", outline_color="#000000", outline_width=0.0, shadow_depth=0.0, box_color="#FFFFFF",
        box_opacity=1.0, accent_color="#7C3AED", max_width=0.82, align="center",
    ),
    "label": OverlayStyle(
        preset="label", font_family="Inter", font_weight=700, font_size=48, uppercase=False,
        text_color="#FFFFFF", outline_color="#000000", outline_width=0.0, shadow_depth=0.0, box_color="#000000",
        box_opacity=0.6, accent_color="#FACC15", max_width=0.7, align="center",
    ),
    "outline": OverlayStyle(
        preset="outline", font_family="Anton", font_weight=400, font_size=110, uppercase=True,
        text_color="#FFFFFF", outline_color="#000000", outline_width=9.0, shadow_depth=0.0, box_color=None,
        box_opacity=0.85, accent_color="#FACC15", max_width=0.9, align="center",
    ),
    "news": OverlayStyle(
        preset="news", font_family="Inter", font_weight=800, font_size=54, uppercase=True,
        text_color="#FFFFFF", outline_color="#000000", outline_width=0.0, shadow_depth=0.0, box_color="#B91C1C",
        box_opacity=0.95, accent_color="#FACC15", max_width=0.9, align="left",
    ),
    "minimal": OverlayStyle(
        preset="minimal", font_family="Inter", font_weight=500, font_size=46, uppercase=False,
        text_color="#FFFFFF", outline_color="#000000", outline_width=1.5, shadow_depth=2.0, box_color=None,
        box_opacity=0.85, accent_color="#A78BFA", max_width=0.8, align="center",
    ),
}

# Average advance width per character class, as a fraction of the ASS font size (libass scales a font so that
# usWinAscent + usWinDescent = font size). Measured from the static files in backend/assets/fonts (hmtx/cmap,
# lower/upper = English letter-frequency weighted means of a-z / A-Z, digit = mean of 0-9, punct = mean of
# . , ! ? ' " - : ; ( )). Shared with frontend/src/lib/overlay-layout.ts through
# backend/tests/fixtures/overlay_wrap_cases.json (regenerated and checked by tests/unit/test_overlay_layout.py).
OVERLAY_FONT_METRICS: dict[str, dict[int, dict[str, float]]] = {
    "Anton": {400: {"space": 0.1352, "upper": 0.2618, "lower": 0.2565, "digit": 0.2756, "punct": 0.1683}},
    "Bebas Neue": {400: {"space": 0.1231, "upper": 0.2935, "lower": 0.2935, "digit": 0.3077, "punct": 0.1868}},
    "Inter": {
        400: {"space": 0.2324, "upper": 0.5459, "lower": 0.4265, "digit": 0.49, "punct": 0.2945},
        500: {"space": 0.2203, "upper": 0.5501, "lower": 0.4336, "digit": 0.4978, "punct": 0.3053},
        600: {"space": 0.2082, "upper": 0.5544, "lower": 0.4406, "digit": 0.5054, "punct": 0.3163},
        700: {"space": 0.1957, "upper": 0.5587, "lower": 0.4477, "digit": 0.5133, "punct": 0.3272},
        800: {"space": 0.1808, "upper": 0.5638, "lower": 0.4564, "digit": 0.5228, "punct": 0.3405},
        900: {"space": 0.1646, "upper": 0.5695, "lower": 0.4658, "digit": 0.5331, "punct": 0.355},
    },
    "Montserrat": {
        400: {"space": 0.1677, "upper": 0.4471, "lower": 0.3564, "digit": 0.373, "punct": 0.1915},
        500: {"space": 0.1722, "upper": 0.4502, "lower": 0.3615, "digit": 0.3778, "punct": 0.1983},
        600: {"space": 0.1767, "upper": 0.4537, "lower": 0.3674, "digit": 0.3838, "punct": 0.2065},
        700: {"space": 0.1812, "upper": 0.4575, "lower": 0.3737, "digit": 0.3899, "punct": 0.215},
        800: {"space": 0.1863, "upper": 0.4617, "lower": 0.3805, "digit": 0.3968, "punct": 0.2247},
        900: {"space": 0.1921, "upper": 0.4661, "lower": 0.3878, "digit": 0.4038, "punct": 0.2346},
    },
    "Poppins": {
        400: {"space": 0.1515, "upper": 0.3477, "lower": 0.3141, "digit": 0.3298, "punct": 0.1866},
        500: {"space": 0.1476, "upper": 0.3561, "lower": 0.3178, "digit": 0.3362, "punct": 0.2032},
        600: {"space": 0.1351, "upper": 0.3624, "lower": 0.3228, "digit": 0.3373, "punct": 0.2118},
        700: {"space": 0.1203, "upper": 0.3696, "lower": 0.3285, "digit": 0.3386, "punct": 0.2216},
        800: {"space": 0.1084, "upper": 0.3756, "lower": 0.3334, "digit": 0.3397, "punct": 0.2299},
        900: {"space": 0.0965, "upper": 0.3817, "lower": 0.3382, "digit": 0.3408, "punct": 0.2381},
    },
}
METRIC_FALLBACK_FAMILY = "Inter"  # unknown families (libass falls back to a system font)
OVERLAY_LINE_HEIGHT = 1.0  # libass line pitch = font size
OVERLAY_BOX_PAD = 0.18  # box padding (fraction of the font size, min 2 px), same as subtitles
POP_MS = 150
FADE_MS = 250
SLIDE_MS = 250
SLIDE_PX = 40  # at 1080 px width
TYPEWRITER_CHAR_MS = 35
TYPEWRITER_MIN_MS = 300
TYPEWRITER_MAX_MS = 1200
_ACCENT_RE = re.compile(r"\*([^\s*](?:[^*\n]*[^\s*])?)\*")  # *word* / *two words* (no inner edge spaces)


def char_class(ch: str) -> str:
    """Metric class of a character: space / digit / upper / lower / punct (Unicode general category)."""
    cat = unicodedata.category(ch)
    if cat == "Zs" or ch in "\t":
        return "space"
    if cat == "Nd":
        return "digit"
    if cat in ("Lu", "Lt"):
        return "upper"
    if cat.startswith("L"):
        return "lower"
    return "punct"


def font_metrics(family: str, weight: int) -> dict[str, float]:
    """Width table of the nearest weight (ties → heavier, like ``resolve_ass_font``) of ``family``."""
    key = family.replace(" ", "").lower()
    table = next((v for k, v in OVERLAY_FONT_METRICS.items() if k.replace(" ", "").lower() == key), None)
    if table is None:
        table = OVERLAY_FONT_METRICS[METRIC_FALLBACK_FAMILY]
    w = min(table, key=lambda k: (abs(k - weight), -k))
    return table[w]


def text_width(text: str, metrics: dict[str, float], size: float) -> float:
    return sum(metrics[char_class(ch)] for ch in text) * size


def parse_accents(text: str) -> list[tuple[str, bool]]:
    """``*word*`` → accented runs (markers removed). The accented text must start and end with a non-space
    character (``5 * 3 = *15*`` accents only ``15``); unmatched asterisks stay literal."""
    runs: list[tuple[str, bool]] = []
    pos = 0
    for m in _ACCENT_RE.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], False))
        runs.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], False))
    return runs


@dataclass(frozen=True)
class OverlayLine:
    chars: list[tuple[str, bool]]  # (character, accented)
    width: float  # estimated px

    @property
    def text(self) -> str:
        return "".join(c for c, _ in self.chars)


@dataclass(frozen=True)
class OverlayLayout:
    font_size: int  # ASS font size (px on the output frame)
    lines: list[OverlayLine]
    max_width: float  # wrap width (px)

    @property
    def block_width(self) -> float:
        return max((ln.width for ln in self.lines), default=0.0)

    @property
    def block_height(self) -> float:
        return len(self.lines) * self.font_size * OVERLAY_LINE_HEIGHT


def overlay_font_size(style: OverlayStyle, width: int) -> int:
    return max(8, math.floor(style.font_size * width / 1080 + 0.5))


def layout_overlay(text: str, style: OverlayStyle, width: int) -> OverlayLayout:
    """Manual line wrapping shared with ``frontend/src/lib/overlay-layout.ts``.

    1. uppercase (when the style says so), 2. ``*accent*`` markers removed (they never count), 3. paragraphs
    split on ``\\n``, 4. words = runs of non-whitespace, 5. greedy fill: a word joins the line when
    ``line + space + word ≤ max_width·W`` (estimated with ``OVERLAY_FONT_METRICS``), otherwise it starts a new
    line; a word wider than the limit stays alone on its line (never broken)."""
    size = overlay_font_size(style, width)
    metrics = font_metrics(style.font_family, style.font_weight)
    limit = style.max_width * width
    display = text.upper() if style.uppercase else text
    chars: list[tuple[str, bool]] = []
    for run, accent in parse_accents(display):
        chars.extend((c, accent) for c in run)
    space_w = metrics["space"] * size
    lines: list[OverlayLine] = []
    paragraphs: list[list[tuple[str, bool]]] = [[]]
    for c in chars:
        if c[0] == "\n":
            paragraphs.append([])
        else:
            paragraphs[-1].append(c)
    for para in paragraphs:
        words: list[list[tuple[str, bool]]] = []
        cur: list[tuple[str, bool]] = []
        for c in para:
            if c[0].isspace():
                if cur:
                    words.append(cur)
                    cur = []
            else:
                cur.append(c)
        if cur:
            words.append(cur)
        line: list[tuple[str, bool]] = []
        line_w = 0.0
        for word in words:
            ww = text_width("".join(c for c, _ in word), metrics, size)
            if line and line_w + space_w + ww <= limit:
                # the joining space takes the accent state of the word before it when both sides are accented
                accent_space = line[-1][1] and word[0][1]
                line = [*line, (" ", accent_space), *word]
                line_w += space_w + ww
            elif line:
                lines.append(OverlayLine(line, line_w))
                line, line_w = list(word), ww
            else:
                line, line_w = list(word), ww
        if line:
            lines.append(OverlayLine(line, line_w))
    return OverlayLayout(font_size=size, lines=lines, max_width=limit)


def _escape_char(c: str) -> str:
    return {"\\": "/", "{": "(", "}": ")"}.get(c, c)


def _overlay_style_line(name: str, style: OverlayStyle, size: int, k: float,
                        fonts_dir: Path | str | None) -> str:
    font = resolve_ass_font(style.font_family, style.font_weight, fonts_dir)
    primary = ass_color(style.text_color)
    if style.box_color:
        border, outl = 3, max(2.0, size * OVERLAY_BOX_PAD)
        outl_c = ass_color(style.box_color, round((1 - style.box_opacity) * 255))
        back = ass_color("#000000", 255 if style.shadow_depth <= 0 else 0x80)
    else:
        border, outl = 1, style.outline_width * k
        outl_c = ass_color(style.outline_color)
        back = ass_color("#000000", 0x60)
    return (f"Style: {name},{font.fontname},{size},{primary},{primary},{outl_c},{back},{font.bold},0,0,0,100,100,0,0,"
            f"{border},{_fmt(outl)},{_fmt(style.shadow_depth * k)},5,0,0,0,1")


def _alpha_tags(style: OverlayStyle) -> tuple[str, str]:
    """(hidden, visible) per-component alpha overrides keeping the style's own outline/box/shadow alpha."""
    if style.box_color:
        outl_a = round((1 - style.box_opacity) * 255)
        back_a = 255 if style.shadow_depth <= 0 else 0x80
    else:
        outl_a, back_a = 0, 0x60
    return ("\\1a&HFF&\\3a&HFF&\\4a&HFF&", f"\\1a&H00&\\3a&H{outl_a:02X}&\\4a&H{back_a:02X}&")


def overlay_event(ov: TextOverlay, style_name: str, layer: int, width: int, height: int) -> str | None:
    """One ASS Dialogue line for an overlay (None when the text is empty after wrapping)."""
    st = ov.style
    lay = layout_overlay(ov.text, st, width)
    if not lay.lines:
        return None
    k = width / 1080
    x, y = round(ov.x * width), round(ov.y * height)
    an = 5
    if st.align == "left":
        an, x = 4, round(ov.x * width - lay.block_width / 2)
    elif st.align == "right":
        an, x = 6, round(ov.x * width + lay.block_width / 2)
    dur_ms = max(1, round((ov.end - ov.start) * 1000))
    tags = [f"\\an{an}", "\\q2"]
    if ov.animation == "slide_up":
        tags.append(f"\\move({x},{y + round(SLIDE_PX * k)},{x},{y},0,{min(SLIDE_MS, dur_ms // 2)})")
        tags.append(f"\\fad({min(SLIDE_MS, dur_ms // 2)},{min(200, dur_ms // 2)})")
    else:
        tags.append(f"\\pos({x},{y})")
    if ov.animation == "fade":
        f = min(FADE_MS, dur_ms // 2)
        tags.append(f"\\fad({f},{f})")
    elif ov.animation == "pop":
        p = min(POP_MS, dur_ms // 2)
        tags.append(f"\\fad({p},{p})\\fscx70\\fscy70\\t(0,{p},\\fscx100\\fscy100)")
    text_c, accent_c = _inline_color(st.text_color), _inline_color(st.accent_color)
    typewriter = ov.animation == "typewriter"
    hidden, visible = _alpha_tags(st)
    n_visible = sum(1 for ln in lay.lines for c, _ in ln.chars if not c.isspace())
    reveal_ms = min(max(TYPEWRITER_MIN_MS, TYPEWRITER_CHAR_MS * n_visible), TYPEWRITER_MAX_MS, round(dur_ms * 0.6))
    out: list[str] = []
    accent_on = False
    idx = 0
    for li, ln in enumerate(lay.lines):
        if li:
            out.append("\\N")
        for c, accent in ln.chars:
            block = ""
            if accent != accent_on:
                block += f"\\c{accent_c if accent else text_c}"
                accent_on = accent
            if typewriter and not c.isspace():
                t0 = round(reveal_ms * idx / max(1, n_visible))
                block += f"{hidden}\\t({t0},{t0 + 1},{visible})"
                idx += 1
            out.append(f"{{{block}}}{_escape_char(c)}" if block else _escape_char(c))
    return (f"Dialogue: {layer},{ass_time(ov.start)},{ass_time(ov.end)},{style_name},,0,0,0,,"
            f"{{{''.join(tags)}}}{''.join(out)}")


def compose_ass(track: SubtitleTrack | None, style: SubtitleStyle, overlays: Sequence[TextOverlay] | None,
                width: int, height: int, fonts_dir: Path | str | None = None) -> str:
    """One ASS script with the subtitles (styles ``Main``/``HBox``, layers 0-1) and the text overlays
    (one style ``Ov<n>`` each, layers ≥ 10 so they are drawn above the subtitles)."""
    if width <= 0 or height <= 0:
        raise AppError(ErrorCode.VALIDATION, "Invalid subtitle canvas size")
    styles, events = _subtitle_parts(track, style, width, height, fonts_dir)
    k = width / 1080
    for i, ov in enumerate(sorted(overlays or [], key=lambda o: (o.start, o.id)), start=1):
        name = f"Ov{i}"
        ev = overlay_event(ov, name, 10 + i, width, height)
        if ev is None:
            continue
        styles.append(_overlay_style_line(name, ov.style, overlay_font_size(ov.style, width), k, fonts_dir))
        events.append(ev)
    header = [
        "[Script Info]",
        "; Generated by Clipper",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        f"Format: {_STYLE_FIELDS}",
        *styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
    ]
    return "\n".join(header) + "\n"


@overload
def to_ass(track: SubtitleTrack | None, style: SubtitleStyle, width: int, height: int,
           fonts_dir: Path | str | None = None, *, overlays: Sequence[TextOverlay] | None = None) -> str: ...


@overload
def to_ass(track: SubtitleTrack | None, style: SubtitleStyle, overlays: Sequence[TextOverlay] | None,
           width: int, height: int, fonts_dir: Path | str | None = None) -> str: ...


def to_ass(track: SubtitleTrack | None, style: SubtitleStyle, *args: Any, **kwargs: Any) -> str:
    """Advanced SubStation script sized for the output frame (PlayRes = output size).

    Accepts the v1 form ``to_ass(track, style, width, height, fonts_dir=None, *, overlays=None)`` and the v2 form
    ``to_ass(track, style, overlays, width, height, fonts_dir=None)``; both produce :func:`compose_ass`."""
    params = list(args)
    overlays: Sequence[TextOverlay] | None = kwargs.pop("overlays", None)
    if params and (params[0] is None or isinstance(params[0], list | tuple)):
        overlays = params.pop(0)
    names = ["width", "height", "fonts_dir"]
    values: dict[str, Any] = dict(zip(names, params, strict=False))
    for key in names:
        if key in kwargs:
            values[key] = kwargs.pop(key)
    if kwargs or "width" not in values or "height" not in values:
        raise TypeError("to_ass(track, style, [overlays,] width, height, fonts_dir=None)")
    return compose_ass(track, style, overlays, int(values["width"]), int(values["height"]),
                       values.get("fonts_dir"))


# --------------------------------------------------------------------------- SRT
def srt_time(t: float) -> str:
    ms = max(0, round(t * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(track: SubtitleTrack) -> str:
    blocks = []
    for i, cue in enumerate(sorted(track.cues, key=lambda c: c.start), start=1):
        text = cue.text.replace("\r", "").strip()
        blocks.append(f"{i}\n{srt_time(cue.start)} --> {srt_time(cue.end)}\n{text}\n")
    return "\n".join(blocks)


# --------------------------------------------------------------------------- translation
class JSONChatClient(Protocol):
    """Subset of ``services.llm.LLMClient`` used here (Appendix A)."""

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], *,
                        images: list[bytes] | None = None, temperature: float = 0.2,
                        token: CancelToken | None = None) -> dict[str, Any]: ...


TRANSLATE_BATCH = 40

_TRANSLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["id", "text"],
            },
        }
    },
    "required": ["translations"],
}

_TRANSLATE_SYSTEM = (
    "You are a professional subtitle translator. Translate each subtitle cue into the target language. "
    "Keep the meaning, tone and register; keep each translation short enough to read in the same time "
    "(similar length to the original). Translate every cue separately and keep its id. Do not merge, split, "
    "skip, explain or add notes. Proper nouns stay as they are. Reply only with the requested JSON."
)


async def translate_track(track: SubtitleTrack, target_language: str, llm: JSONChatClient, model: str,
                          token: CancelToken | None = None) -> SubtitleTrack:
    """Translate cue texts with the local LLM keeping cue timing; per-word timing is dropped."""
    target = target_language.strip()
    if not target:
        raise AppError(ErrorCode.VALIDATION, "Target language is required")
    translated: dict[int, str] = {}
    cues = track.cues
    for b in range(0, len(cues), TRANSLATE_BATCH):
        if token:
            token.raise_if_cancelled()
        batch = cues[b:b + TRANSLATE_BATCH]
        pending = {c.id: c.text for c in batch}
        for attempt in range(2):
            payload = [{"id": cid, "text": text} for cid, text in pending.items()]
            user = (
                f"Source language: {track.language or 'auto-detect'}\n"
                f"Target language: {target}\n"
                f"Cues (JSON):\n{json.dumps(payload, ensure_ascii=False)}"
            )
            result = await llm.chat_json(model, _TRANSLATE_SYSTEM, user, _TRANSLATION_SCHEMA,
                                         temperature=0.2, token=token)
            items = result.get("translations") if isinstance(result, dict) else None
            if not isinstance(items, list):
                items = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                cid, text = it.get("id"), it.get("text")
                if isinstance(cid, int) and cid in pending and isinstance(text, str) and text.strip():
                    translated[cid] = text.strip()
                    pending.pop(cid)
            if not pending:
                break
            log.warning("translation batch incomplete, retrying missing cues",
                        extra=ctx(missing=len(pending), attempt=attempt + 1))
        if pending:
            raise AppError(ErrorCode.LLM_BAD_RESPONSE,
                           f"The LLM did not return translations for {len(pending)} subtitle cue(s)",
                           recoverable=True, details={"missing_ids": sorted(pending)})
    new_cues = [c.model_copy(update={"text": translated[c.id], "words": []}) for c in cues]
    log.info("subtitles translated", extra=ctx(cues=len(new_cues), target=target, model=model))
    return SubtitleTrack(language=target, translated_from=track.language, edited=track.edited, cues=new_cues)
