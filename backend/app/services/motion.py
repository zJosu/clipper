"""Motion graphics layer (``MotionSpec``) rendered with HyperFrames.

What it adds to a clip (the elements that lift retention on Shorts / TikTok / Reels):

* **keywords**: the key word of a moment pops on screen, with an emoji, while it is said;
* **progress bar**: a thin bar that fills over the clip (viewers stay to see it end);
* **call to action**: a short line at the end ("Follow for part 2 👇").

Rendering: ``motion/template/index.html`` is ONE HyperFrames composition (HTML + GSAP, transparent background).
:func:`render_overlay` copies it into a work directory with the output size/duration, passes the spec with
``--variables-file`` and runs ``hyperframes render --format mov`` (ProRes 4444 with alpha); FFmpeg overlays the
result after the captions (``RenderSpec.motion_path``). The editor plays the same template live
(``GET /api/media/motion/index.html``, ``?editor=1`` mode), so the preview and the MP4 match.

Overlay files are named after a hash of everything that changes their pixels (spec, size, fps, duration and the
template/fonts), so a render reuses them and the preview staleness check needs no file signature.

Generation: :func:`generate_motion` asks the LLM ONCE for many clips which words of the transcript deserve a
keyword (by word index, so the timing comes from Whisper, never from the model) plus an emoji and the call to
action. Without an LLM it falls back to the clip's measured emphasis (numbers, strong words, exclamations).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.logging_setup import ctx
from app.schemas.analysis import Word
from app.schemas.composition import ClipSegment, MotionKeyword, MotionSpec
from app.services import autoedit

log = logging.getLogger(__name__)

MOTION_TEMPLATE_VERSION = 1
MIN_NODE_VERSION = (22, 19)
FONT_FILES = ("Montserrat-Black.ttf", "Inter-ExtraBold.ttf", "BebasNeue-Regular.ttf")
HYPERFRAMES_ENV = {
    "HYPERFRAMES_NO_TELEMETRY": "1",  # never send usage telemetry
    "DO_NOT_TRACK": "1",
    "HYPERFRAMES_NO_UPDATE_CHECK": "1",
    "HYPERFRAMES_NO_AUTO_INSTALL": "1",
    "HYPERFRAMES_NO_OPTIONAL_INSTALL": "1",
}
RENDER_TIMEOUT_S = 900.0

# keyword placement
KEYWORD_MIN_S = 0.9
KEYWORD_MAX_S = 1.6
KEYWORD_LEAD_S = 0.05  # appears just before the word is heard
KEYWORD_GAP_S = 1.2  # between the end of one keyword and the next one
HOOK_CLEARANCE_S = 0.3  # after the hook title disappears
DEFAULT_HOOK_S = 2.5  # no keyword this early when the clip has no hook overlay
MAX_WORDS_PER_CLIP = 420
MAX_MOTION_CLIPS_PER_REQUEST = 12
MOTION_TEMPERATURE = 0.4


# =========================================================================== availability
def motion_dir() -> Path:
    return Path(get_settings().motion_dir)


def template_file() -> Path:
    return motion_dir() / "template" / "index.html"


def cli_file() -> Path:
    return motion_dir() / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"


def gsap_file() -> Path:
    return motion_dir() / "node_modules" / "gsap" / "dist" / "gsap.min.js"


def font_file(name: str) -> Path | None:
    """One of the template fonts (``None`` for any other name)."""
    if name not in FONT_FILES:
        return None
    return Path(get_settings().fonts_dir) / name


@lru_cache(maxsize=4)
def _node_version(node_bin: str) -> tuple[int, ...] | None:
    try:
        out = subprocess.run([node_bin, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", (out.stdout or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def availability() -> tuple[bool, str | None]:
    """(available, what is missing) — checked before every render and shown in Capabilities."""
    node_bin = get_settings().node_bin
    version = _node_version(node_bin)
    if version is None:
        return False, "Node.js was not found: install it with `brew install node` to render motion graphics"
    if version[:2] < MIN_NODE_VERSION:
        need = ".".join(map(str, MIN_NODE_VERSION))
        return False, f"Motion graphics need Node.js {need} or newer (found {'.'.join(map(str, version))})"
    if not template_file().is_file():
        return False, f"Motion template missing: {template_file()}"
    if not cli_file().is_file() or not gsap_file().is_file():
        return False, "HyperFrames is not installed: run `npm ci` in the motion/ folder (./scripts/start.sh does it)"
    missing = [f for f in FONT_FILES if not (Path(get_settings().fonts_dir) / f).is_file()]
    if missing:
        return False, f"Fonts missing for motion graphics: {', '.join(missing)} (run ./scripts/fetch_assets.sh)"
    return True, None


def require_available() -> None:
    ok, problem = availability()
    if not ok:
        raise AppError(ErrorCode.MOTION_UNAVAILABLE, problem or "Motion graphics are not available",
                       recoverable=True)


# =========================================================================== render payload and cache key
def render_payload(motion: MotionSpec, duration: float) -> dict[str, Any]:
    """The ``spec`` variable of the template (only what is drawn; keywords past the end are dropped)."""
    keywords = sorted((k for k in motion.keywords if k.t < duration), key=lambda k: k.t)
    return {
        "duration": round(max(0.1, duration), 3),
        "style": motion.style,
        "accent": motion.accent,
        "keywords": [{"t": round(k.t, 3), "duration": round(k.duration, 3), "text": k.text,
                      "emoji": k.emoji or None} for k in keywords],
        "progress_bar": motion.progress_bar,
        "cta": (motion.cta or "").strip() or None,
        "cta_duration": round(motion.cta_duration, 3),
    }


@lru_cache(maxsize=8)
def _assets_digest(template_sig: tuple[int, int], fonts_sig: tuple[tuple[int, int], ...]) -> str:
    h = hashlib.sha256(f"v{MOTION_TEMPLATE_VERSION}".encode())
    h.update(template_file().read_bytes())
    h.update(json.dumps(fonts_sig).encode())
    return h.hexdigest()[:16]


def assets_digest() -> str:
    """Hash of the template and fonts (a new look invalidates every cached overlay)."""
    tpl = template_file()
    t_sig = (tpl.stat().st_size, tpl.stat().st_mtime_ns) if tpl.is_file() else (0, 0)
    f_sig = []
    for name in FONT_FILES:
        f = Path(get_settings().fonts_dir) / name
        f_sig.append((f.stat().st_size, f.stat().st_mtime_ns) if f.is_file() else (0, 0))
    return _assets_digest(t_sig, tuple(f_sig))


def fps_arg(fps: float) -> str:
    """HyperFrames ``--fps``: integer or an FFmpeg-style rational (29.97 → 30000/1001)."""
    if abs(fps - round(fps)) < 1e-6:
        return str(round(fps))
    ntsc = round(fps * 1.001)
    if abs(fps - ntsc / 1.001) < 0.005:  # 23.976, 29.97, 59.94
        return f"{ntsc * 1000}/1001"
    frac = Fraction(fps).limit_denominator(1001)
    return f"{frac.numerator}/{frac.denominator}"


def overlay_key(motion: MotionSpec, duration: float, width: int, height: int, fps: float) -> str:
    data = {"spec": render_payload(motion, duration), "w": width, "h": height, "fps": fps_arg(fps),
            "assets": assets_digest()}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:20]


def overlay_path(directory: Path, kind: str, motion: MotionSpec, duration: float, width: int, height: int,
                 fps: float) -> Path:
    """Where the overlay of this exact layer lives (pure: nothing is rendered)."""
    return Path(directory) / f"motion_{kind}_{overlay_key(motion, duration, width, height, fps)}.mov"


# =========================================================================== render
_render_locks: dict[str, threading.Lock] = {}
_render_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    with _render_locks_guard:
        return _render_locks.setdefault(str(path), threading.Lock())


def _template_html(width: int, height: int, duration: float) -> str:
    return (template_file().read_text(encoding="utf-8")
            .replace("__W__", str(int(width))).replace("__H__", str(int(height)))
            .replace("__DURATION__", f"{max(0.1, duration):.3f}"))


def editor_template_html(width: int, height: int) -> str:
    """The template for the editor's live preview (``?editor=1`` mode; the duration comes with each spec)."""
    return _template_html(width, height, 10.0)


_PROGRESS_RE = re.compile(r"@hf-progress\s+(\{.*\})")


def render_overlay(
    dest: Path,
    motion: MotionSpec,
    duration: float,
    width: int,
    height: int,
    fps: float,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> Path:
    """Render the transparent overlay to ``dest`` (MOV, ProRes 4444 + alpha) unless it already exists.

    When ``dest`` is a cache file (``motion_<kind>_<hash>.mov``) the other overlays of that kind in the same
    directory are removed afterwards (one per kind is kept); other names are left alone.
    """
    dest = Path(dest)
    if dest.is_file():
        return dest
    require_available()
    with _lock_for(dest):
        if dest.is_file():
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        work = dest.parent / f".motion-{uuid.uuid4().hex[:8]}"
        part = work / "out.mov"
        try:
            work.mkdir()
            (work / "index.html").write_text(_template_html(width, height, duration), encoding="utf-8")
            shutil.copyfile(gsap_file(), work / "gsap.min.js")
            (work / "fonts").mkdir()
            for name in FONT_FILES:
                shutil.copyfile(Path(get_settings().fonts_dir) / name, work / "fonts" / name)
            (work / "vars.json").write_text(json.dumps({"spec": render_payload(motion, duration)}), encoding="utf-8")
            _run_hyperframes(work, part, fps, token, progress)
            if not part.is_file() or part.stat().st_size == 0:
                raise AppError(ErrorCode.FFMPEG_FAILED, "The motion graphics render produced no file",
                               recoverable=True)
            os.replace(part, dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        parts = dest.name.split("_")
        if len(parts) >= 3 and parts[0] == "motion":  # cache files only: one overlay per kind is kept
            for old in dest.parent.glob(f"motion_{parts[1]}_*.mov"):
                if old != dest:
                    old.unlink(missing_ok=True)
    log.info("motion overlay rendered", extra=ctx(path=str(dest), size=f"{width}x{height}",
                                                  duration=round(duration, 2), keywords=len(motion.keywords)))
    return dest


def _run_hyperframes(work: Path, out: Path, fps: float, token: CancelToken | None, progress: ProgressFn) -> None:
    settings = get_settings()
    cmd = [settings.node_bin, str(cli_file()), "render", str(work), "--format", "mov", "-o", str(out),
           "--fps", fps_arg(fps), "--quality", "draft", "--variables-file", str(work / "vars.json"),
           "--workers", str(settings.motion_workers)]
    env = {**os.environ, **HYPERFRAMES_ENV}
    ffmpeg_dir = str(Path(settings.ffmpeg_bin).parent)
    if ffmpeg_dir and ffmpeg_dir != ".":
        env["PATH"] = ffmpeg_dir + os.pathsep + env.get("PATH", "")
    tail: deque[str] = deque(maxlen=40)
    if token:
        token.raise_if_cancelled()
    progress(0.0, "Rendering motion graphics")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                                cwd=str(work), start_new_session=True)
    except OSError as exc:
        raise AppError(ErrorCode.MOTION_UNAVAILABLE, f"Could not start Node.js: {exc}", recoverable=True) from exc
    if token:
        token.register(proc.pid)
    timer = threading.Timer(RENDER_TIMEOUT_S, lambda: _kill(proc))
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            m = _PROGRESS_RE.search(line)
            if m:
                with contextlib.suppress(ValueError, TypeError):
                    pct = float(json.loads(m.group(1)).get("pct", 0))
                    progress(max(0.0, min(1.0, pct / 100.0)), "Rendering motion graphics")
                continue
            if line.strip() and "█" not in line:
                tail.append(line[:300])
        rc = proc.wait()
    finally:
        timer.cancel()
        if token:
            token.unregister(proc.pid)
    if token and token.cancelled:
        raise CancelledError()
    if rc != 0:
        detail = next((t for t in reversed(tail) if "error" in t.lower()), tail[-1] if tail else "unknown error")
        log.warning("motion render failed", extra=ctx(rc=rc, tail="\n".join(tail)[-2000:]))
        raise AppError(ErrorCode.FFMPEG_FAILED, f"Motion graphics render failed: {detail}", recoverable=True,
                       details={"exit_code": rc})
    progress(1.0, "Motion graphics ready")


def _kill(proc: subprocess.Popen[str]) -> None:
    from app.core.proc import kill_process_group

    kill_process_group(proc.pid)


# =========================================================================== generation (AI keywords)
@dataclass(frozen=True)
class MotionInput:
    """One clip as the generator sees it: its words in OUTPUT time and where keywords may go."""

    clip_id: str
    title: str
    duration: float
    words: tuple[tuple[str, float, float], ...]  # (text, output start, output end)
    earliest: float = DEFAULT_HOOK_S  # no keyword before (hook title on screen)
    category: str = ""


def motion_input(clip_id: str, title: str, segments: Sequence[ClipSegment], words: Sequence[Word], *,
                 hook_end: float | None = None, category: str = "") -> MotionInput:
    tl = autoedit.OutputTimeline.of(segments)
    items = autoedit._clip_words(words, tl)
    earliest = (hook_end + HOOK_CLEARANCE_S) if hook_end is not None else DEFAULT_HOOK_S
    return MotionInput(
        clip_id=clip_id, title=title, duration=tl.total, category=category,
        words=tuple((w.text.strip(), round(a, 3), round(b, 3)) for w, a, b in items if w.text.strip()),
        earliest=min(earliest, max(0.0, tl.total * 0.5)),
    )


def max_keywords(duration: float) -> int:
    """About one keyword every 6 s, 2–8 per clip."""
    return max(2, min(8, int(duration // 6)))


MOTION_SYSTEM = """You design the on-screen motion graphics of short vertical videos (TikTok, Reels, Shorts).
Your goal is retention: viewers keep watching when the key word of a moment pops on screen with an emoji.

For each clip you get its transcript as numbered words. Choose the most impactful moments: numbers, money,
surprising claims, strong emotions, punchlines, names, the payoff. For each moment return:
- "word": the index of the word where it is said (the keyword appears exactly then),
- "text": 1 to 3 words to show, faithful to what is said (you may condense: "one million dollars" → "1 MILLION"),
  in the language of the transcript; never invent facts,
- "emoji": exactly one emoji that fits.
Spread the moments out, at least 4 seconds apart, and respect the requested maximum. Prefer fewer, stronger
moments over many weak ones.

Also write "cta": a short call to action for the end of the clip (max 6 words, in the transcript language,
no emoji, no hashtags), e.g. "Follow for part 2" when the story clearly continues, otherwise something like
"Follow for more". Answer only with JSON."""


def motion_schema(refs: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "clips": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": list(refs)},
                        "keywords": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "word": {"type": "integer"},
                                    "text": {"type": "string"},
                                    "emoji": {"type": "string"},
                                },
                                "required": ["word", "text", "emoji"],
                            },
                        },
                        "cta": {"type": "string"},
                    },
                    "required": ["id", "keywords", "cta"],
                },
            },
        },
        "required": ["clips"],
    }


def _clip_block(ref: str, item: MotionInput) -> str:
    usable = [(i, w) for i, w in enumerate(item.words) if item.earliest <= w[1] < item.duration - 0.6]
    shown = usable[:MAX_WORDS_PER_CLIP]
    words = " ".join(f"{i}:{w[0]}" for i, w in shown) or "(no speech)"
    return (f"[{ref}] title: {item.title.strip()[:120]}\n"
            f"duration: {item.duration:.0f} s · max keywords: {max_keywords(item.duration)}\n"
            f"words: {words}")


def build_motion_prompt(items: Sequence[MotionInput], language: str | None) -> tuple[str, list[str]]:
    refs = [f"C{i + 1}" for i in range(len(items))]
    blocks = "\n\n".join(_clip_block(r, it) for r, it in zip(refs, items, strict=True))
    lang = autoedit.language_name(language)
    head = f"Language of the clips: {lang}." if lang else "Write in the language of each transcript."
    return f"{head}\n\n{blocks}", refs


_EMOJI_ONLY_RE = autoedit._EMOJI_RE


def clean_emoji(text: str | None) -> str | None:
    """First emoji cluster of ``text`` (``None`` when there is none)."""
    if not text:
        return None
    m = _EMOJI_ONLY_RE.search(text)
    if not m:
        return None
    value = m.group(0)
    return value[:16] if value.strip("\ufe0f\u200d") else None


def clean_keyword_text(text: str) -> str:
    value = autoedit.strip_emojis(" ".join(str(text or "").split())).strip(" \"'“”«».,;:")
    words = value.split()
    if len(words) > 3:
        value = " ".join(words[:3])
    return value[:28].strip()


def clean_cta(text: str | None) -> str | None:
    value = autoedit.strip_emojis(" ".join(str(text or "").split())).strip(" \"'“”«»")
    value = re.sub(r"(?<!\w)#\w+", "", value).strip()
    words = value.split()
    if not words:
        return None
    return " ".join(words[:8])[:48].strip() or None


def place_keywords(item: MotionInput, picks: Sequence[tuple[int, str, str | None]], *,
                   cta: bool, cta_duration: float = 2.5, origin: str = "ai") -> list[MotionKeyword]:
    """Turn (word index, text, emoji) picks into timed keywords that never overlap nor cover the hook / CTA."""
    limit = max_keywords(item.duration)
    latest = item.duration - (cta_duration + 0.2 if cta else 0.3)
    out: list[MotionKeyword] = []
    busy_until = item.earliest
    seen: set[str] = set()
    for idx, text, emoji in sorted(picks, key=lambda p: p[0]):
        if len(out) >= limit or not (0 <= idx < len(item.words)):
            continue
        text = clean_keyword_text(text)
        key = text.casefold()
        if not text or key in seen:
            continue
        start = max(0.0, item.words[idx][1] - KEYWORD_LEAD_S)
        if start < busy_until:
            continue
        # stays while the phrase is said, within the bounds
        phrase_end = item.words[idx][2]
        for j in range(idx + 1, min(len(item.words), idx + 4)):
            if item.words[j][1] - phrase_end > 0.3:
                break
            phrase_end = item.words[j][2]
        duration = min(KEYWORD_MAX_S, max(KEYWORD_MIN_S, phrase_end - start + 0.35))
        if start + duration > latest:
            continue
        out.append(MotionKeyword(id=autoedit.new_element_id("kw-"), t=round(start, 3), duration=round(duration, 3),
                                 text=text, emoji=clean_emoji(emoji), origin=origin))  # type: ignore[arg-type]
        seen.add(key)
        busy_until = start + duration + KEYWORD_GAP_S
    return out


def fallback_picks(item: MotionInput) -> list[tuple[int, str, str | None]]:
    """Without an LLM: numbers, strong words and exclamations of the clip itself (no emoji, nothing invented)."""
    scored: list[tuple[float, int]] = []
    for i, (text, start, _end) in enumerate(item.words):
        if start < item.earliest:
            continue
        raw = text.strip()
        norm = autoedit._norm_word(raw)
        score = 0.0
        if autoedit._NUMBER_RE.search(raw):
            score = 0.9
        elif norm in autoedit.STRONG_WORDS:
            score = 0.7
        elif "!" in raw or "¡" in raw:
            score = 0.6
        if score and len(norm) >= 2:
            scored.append((score, i))
    scored.sort(key=lambda s: (-s[0], s[1]))
    picks: list[tuple[int, str, str | None]] = [(i, item.words[i][0], None) for _s, i in scored[: max_keywords(item.duration) * 2]]
    return picks


def fallback_motion(item: MotionInput, base: MotionSpec | None = None) -> MotionSpec:
    base = base or MotionSpec()
    keywords = place_keywords(item, fallback_picks(item), cta=bool(base.cta), cta_duration=base.cta_duration)
    return base.model_copy(update={"keywords": keywords})


def _from_answer(item: MotionInput, entry: dict[str, Any], base: MotionSpec) -> MotionSpec:
    picks: list[tuple[int, str, str | None]] = []
    for kw in entry.get("keywords") or []:
        if not isinstance(kw, dict):
            continue
        try:
            idx = int(kw.get("word"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        picks.append((idx, str(kw.get("text") or ""), str(kw.get("emoji") or "") or None))
    cta = clean_cta(entry.get("cta"))
    keywords = place_keywords(item, picks, cta=bool(cta), cta_duration=base.cta_duration)
    if not keywords:  # the model picked nothing usable: keep the measured emphasis
        keywords = place_keywords(item, fallback_picks(item), cta=bool(cta), cta_duration=base.cta_duration)
    return base.model_copy(update={"keywords": keywords, "cta": cta})


async def generate_motion(
    items: Sequence[MotionInput],
    language: str | None,
    llm: autoedit.ChatLLM | None,
    model: str | None,
    token: CancelToken | None = None,
    *,
    base: MotionSpec | None = None,
    fallback_on_error: bool = True,
) -> dict[str, MotionSpec]:
    """Motion layer per clip id (keywords + call to action) from ONE LLM request per 12 clips.

    ``base`` gives the look (style, accent, progress bar). Clips the model skips, ``llm=None`` and LLM errors
    (when ``fallback_on_error``) fall back to the measured emphasis; cancellation always propagates.
    """
    base = base or MotionSpec()
    result = {it.clip_id: fallback_motion(it, base) for it in items}
    if llm is None or not model or not items:
        return result
    for i in range(0, len(items), MAX_MOTION_CLIPS_PER_REQUEST):
        chunk = [it for it in items[i:i + MAX_MOTION_CLIPS_PER_REQUEST] if it.words]
        if not chunk:
            continue
        user, refs = build_motion_prompt(chunk, language)
        try:
            data = await llm.chat_json(model, MOTION_SYSTEM, user, motion_schema(refs),
                                       temperature=MOTION_TEMPERATURE, token=token)
        except AppError as exc:
            if exc.code == ErrorCode.CANCELLED or not fallback_on_error:
                raise
            log.warning("motion generation failed, using measured emphasis",
                        extra=ctx(error=exc.message, clips=len(chunk)))
            continue
        by_ref = dict(zip(refs, chunk, strict=True))
        for entry in data.get("clips") or []:
            if not isinstance(entry, dict):
                continue
            item = by_ref.get(str(entry.get("id", "")).strip().upper())
            if item is not None:
                result[item.clip_id] = _from_answer(item, entry, base)
    return result
