"""Subtitles: cue building from word timestamps, presets, ASS (per-word highlight) / SRT writers, retiming for
silence removal and LLM translation.

Burned subtitles are rendered by libass with ``fontsdir`` = ``Settings.fonts_dir``. libass cannot pick weights
inside variable fonts, so we reference STATIC font files through their legacy family names
(``"Montserrat ExtraBold"``, ``"Inter SemiBold"``…), see :func:`resolve_ass_font`.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.logging_setup import ctx
from app.schemas.analysis import Transcript, Word
from app.schemas.editing import SubtitleCue, SubtitleStyle, SubtitleTrack, SubtitleWord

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


def to_ass(track: SubtitleTrack, style: SubtitleStyle, width: int, height: int,
           fonts_dir: Path | str | None = None) -> str:
    """Advanced SubStation script sized for the output frame (PlayRes = output size)."""
    if width <= 0 or height <= 0:
        raise AppError(ErrorCode.VALIDATION, "Invalid subtitle canvas size")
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

    fields = "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, " \
             "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, " \
             "MarginL, MarginR, MarginV, Encoding"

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

    header = [
        "[Script Info]",
        "; Generated by ClipStudio AI",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        f"Format: {fields}",
        *styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
    ]
    return "\n".join(header) + "\n"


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
