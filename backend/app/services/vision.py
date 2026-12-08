"""Keyframe selection, extraction and captioning with a local multimodal LLM (ARCHITECTURE §4, §6).

Used mainly for videos without dialogue (gameplay, action, music videos) so the semantic analysis has a textual
description of what happens on screen. Captions are referenced by id (``[V7 03:40] ...``) by the LLM prompt.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from numpy.typing import NDArray

from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.analysis import KeyframeCaption, SceneList, VisionCaptions, VisualSample, VisualSignals

if TYPE_CHECKING:
    from app.services.llm import LLMClient

log = logging.getLogger(__name__)

EDGE_GUARD_S = 0.3  # avoid transition frames at scene boundaries
LONG_SCENE_S = 20.0  # scenes longer than this get extra keyframes ...
LONG_SCENE_STEP_S = 15.0  # ... roughly every 15 s
MIN_GAP_S = 0.5  # keyframes closer than this are duplicates
KEYFRAME_WIDTH = 384  # measured: 512 → 384 px saves ~0.4 s of prompt evaluation per frame, same captions
KEYFRAME_JPEG_Q = 5  # ffmpeg mjpeg qscale (2 = best); ~7 KB per 384 px frame
# Cache sub-directory of the extracted JPEGs: encodes the format so frames of another size/quality (e.g. from an
# older version) are never reused under new parameters.
KEYFRAME_DIR = f"keyframes_{KEYFRAME_WIDTH}q{KEYFRAME_JPEG_Q}"
# Near-duplicate keyframes (static shots, a speaker on the same background…) are not captioned twice.
DUP_MAX_HAMMING = 10  # of 64 dHash bits
DUP_MIN_HIST_CORR = 0.90  # HSV histogram correlation
DUP_DROP_WINDOW_S = 60.0  # duplicate of a nearby frame → dropped; of a distant one → caption reused
# Output tokens dominate the VLM latency (~25 tok/s): measured A/B on 12 frames, 25 words + 6 elements →
# 15 words + 3 elements cut generation from 67 to 53 tokens (-0.9 s/frame) with the same key content.
MAX_CAPTION_WORDS = 18
MAX_ELEMENTS = 4

CAPTION_SYSTEM = (
    "You describe single video frames for a video-editing assistant. Be factual and concise: describe only what "
    "is clearly visible, never guess names, story or context. Answer in English with the requested JSON."
)
CAPTION_USER = (
    "Describe this video frame.\n"
    f"- caption: one short factual sentence (max {MAX_CAPTION_WORDS} words) of what is happening.\n"
    "- people: number of clearly visible people (0 if none).\n"
    "- action: action/intensity level from 0 (static, calm) to 10 (explosions, fights, chases, extreme motion).\n"
    f"- elements: up to {MAX_ELEMENTS} notable visible elements, short lowercase nouns (e.g. vehicle, explosion, "
    "weapon, game ui, on-screen text, logo, animal, crowd, screen)."
)
CAPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "people": {"type": "integer", "minimum": 0},
        "action": {"type": "integer", "minimum": 0, "maximum": 10},
        "elements": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_ELEMENTS},
    },
    "required": ["caption", "people", "action", "elements"],
}


# --------------------------------------------------------------------------- selection
def _frame_score(s: VisualSample) -> float:
    """Representative-frame score within a scene: motion × sharpness (sharpness alone breaks ties)."""
    return (s.motion + 0.05) * (s.sharpness + 0.05)


def _interest(s: VisualSample) -> float:
    """How visually interesting a keyframe is, used to drop the least interesting ones over budget."""
    return 0.45 * s.motion + 0.25 * s.sharpness + 0.15 * s.colorfulness + (0.15 if s.faces else 0.0)


def _best_in(samples: list[VisualSample], lo: float, hi: float) -> VisualSample | None:
    window = [s for s in samples if lo <= s.t <= hi]
    return max(window, key=_frame_score) if window else None


def select_keyframes(
    scenes: SceneList | None,
    visual: VisualSignals | None,
    duration: float,
    max_frames: int = 40,
) -> list[float]:
    """Pick representative keyframe times (sorted, unique, within ``[0, duration)``).

    * one per scene: the sample with max motion × sharpness, avoiding the first/last 0.3 s of the scene;
    * scenes longer than 20 s get one extra keyframe per ~15 s window;
    * over ``max_frames``: one keyframe per ``duration / max_frames`` bucket is kept first (temporal coverage),
      the remaining budget goes to the most visually interesting ones.

    Without visual signals the scene midpoints (and long-scene window midpoints) are used.
    """
    if duration <= 0 or max_frames <= 0:
        return []
    spans = [(s.start, s.end) for s in scenes.scenes] if scenes and scenes.scenes else [(0.0, duration)]
    samples = sorted(visual.samples, key=lambda s: s.t) if visual else []
    last_t = max(0.0, duration - 0.05)

    # (time, interest)
    picks: list[tuple[float, float]] = []
    for start, end in spans:
        start, end = max(0.0, start), min(duration, end)
        if end <= start:
            continue
        length = end - start
        n_windows = max(1, math.ceil(length / LONG_SCENE_STEP_S)) if length > LONG_SCENE_S else 1
        step = length / n_windows
        for k in range(n_windows):
            w0, w1 = start + k * step, start + (k + 1) * step
            lo = max(w0, start + EDGE_GUARD_S)
            hi = min(w1, end - EDGE_GUARD_S)
            if hi < lo:  # very short scene: use its middle
                lo = hi = (w0 + w1) / 2
            best = _best_in(samples, lo, hi)
            if best is not None:
                picks.append((min(best.t, last_t), _interest(best)))
            else:
                picks.append((min((lo + hi) / 2, last_t), 0.0))

    # de-duplicate near-identical times (keep the more interesting)
    picks.sort()
    dedup: list[tuple[float, float]] = []
    for t, score in picks:
        if dedup and t - dedup[-1][0] < MIN_GAP_S:
            if score > dedup[-1][1]:
                dedup[-1] = (t, score)
            continue
        dedup.append((t, score))

    if len(dedup) <= max_frames:
        return [round(t, 3) for t, _ in dedup]

    # over budget: guarantee coverage (best per bucket), then fill with the most interesting leftovers
    bucket = duration / max_frames
    best_per_bucket: dict[int, int] = {}
    for i, (t, score) in enumerate(dedup):
        b = min(max_frames - 1, int(t / bucket))
        if b not in best_per_bucket or score > dedup[best_per_bucket[b]][1]:
            best_per_bucket[b] = i
    chosen = set(best_per_bucket.values())
    leftovers = sorted((i for i in range(len(dedup)) if i not in chosen), key=lambda i: dedup[i][1], reverse=True)
    for i in leftovers:
        if len(chosen) >= max_frames:
            break
        chosen.add(i)
    return sorted(round(dedup[i][0], 3) for i in chosen)


# --------------------------------------------------------------------------- extraction
def keyframe_filename(index: int, t: float) -> str:
    return f"kf_{index:04d}_{round(t * 1000):09d}.jpg"


def keyframe_time(path: Path) -> float | None:
    """Inverse of :func:`keyframe_filename` (time in seconds) or ``None`` if the name does not match."""
    parts = path.stem.split("_")
    if len(parts) != 3 or parts[0] != "kf" or not parts[2].isdigit():
        return None
    return int(parts[2]) / 1000.0


def extract_keyframe_pairs(
    media_path: Path, times: list[float], out_dir: Path, token: CancelToken | None = None
) -> list[tuple[float, Path]]:
    """Extract one 384 px JPEG per time (fast input seek, one FFmpeg process per frame).

    Failed frames are logged and skipped; the result keeps (time, path) aligned. Existing non-empty files are
    reused (resume after interruption). Cancellation raises ``CancelledError``.
    """
    if not media_path.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Media file not found: {media_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out: list[tuple[float, Path]] = []
    failures = 0
    started = time.monotonic()
    for i, t in enumerate(times):
        if token is not None:
            token.raise_if_cancelled()
        dest = out_dir / keyframe_filename(i, t)
        if dest.is_file() and dest.stat().st_size > 0:
            out.append((t, dest))
            continue
        tmp = dest.with_name(f".{dest.stem}.partial.jpg")
        args = [
            "-ss", f"{max(0.0, t):.3f}", "-i", str(media_path),
            "-frames:v", "1", "-an", "-sn",
            "-vf", f"scale={KEYFRAME_WIDTH}:-2",
            "-q:v", str(KEYFRAME_JPEG_Q), "-f", "image2", "-c:v", "mjpeg",
            str(tmp),
        ]  # fmt: skip
        try:
            run_ffmpeg(args, token=token, message="Extracting keyframes")
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise AppError(ErrorCode.FFMPEG_FAILED, "no frame decoded at this time")
            tmp.replace(dest)
            out.append((t, dest))
        except CancelledError:
            raise
        except AppError as exc:
            failures += 1
            log.warning("keyframe extraction failed", extra=ctx(t=t, media=str(media_path), error=exc.message))
        finally:
            tmp.unlink(missing_ok=True)
    log.info(
        "keyframes extracted",
        extra=ctx(requested=len(times), extracted=len(out), failed=failures,
                  seconds=round(time.monotonic() - started, 2)),
    )
    return out


def extract_keyframes(
    media_path: Path, times: list[float], out_dir: Path, token: CancelToken | None = None
) -> list[Path]:
    """Appendix A signature. Failed frames are skipped, so use :func:`extract_keyframe_pairs` (or
    :func:`keyframe_time` on the returned names) to keep times aligned with paths."""
    return [p for _, p in extract_keyframe_pairs(media_path, times, out_dir, token)]


# --------------------------------------------------------------------------- near-duplicate frames
@dataclass(frozen=True)
class FrameSignature:
    dhash: int  # 64-bit difference hash of the 9x8 grayscale thumbnail
    hist: NDArray[np.float32]  # normalized HSV histogram (16 hue x 4 saturation bins)


def frame_signature(path: Path) -> FrameSignature | None:
    """Perceptual signature of an image file, or ``None`` if it cannot be decoded."""
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None or img.size == 0:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    dhash = 0
    for b in bits:
        dhash = (dhash << 1) | int(b)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 4], [0, 180, 0, 256]).astype(np.float32)
    cv2.normalize(hist, hist)
    return FrameSignature(dhash, hist)


def is_near_duplicate(a: FrameSignature, b: FrameSignature) -> bool:
    if (a.dhash ^ b.dhash).bit_count() > DUP_MAX_HAMMING:
        return False
    return float(cv2.compareHist(a.hist, b.hist, cv2.HISTCMP_CORREL)) >= DUP_MIN_HIST_CORR


def plan_captions(times: list[float], paths: list[Path]) -> list[int | None]:
    """For each frame: ``None`` → caption it; ``j`` → near-duplicate of frame ``j`` (an earlier captioned frame).

    Duplicates within ``DUP_DROP_WINDOW_S`` of their original are meant to be dropped, distant ones reuse its
    caption (the scene comes back later: keep the temporal coverage, skip the VLM call).
    """
    plan: list[int | None] = []
    kept: list[tuple[int, FrameSignature]] = []
    for i, path in enumerate(paths):
        sig = frame_signature(path)
        match = None
        if sig is not None:
            # prefer the closest earlier original in time
            for j, other in sorted(kept, key=lambda js: abs(times[i] - times[js[0]])):
                if is_near_duplicate(sig, other):
                    match = j
                    break
        plan.append(match)
        if match is None and sig is not None:
            kept.append((i, sig))
    return plan


# --------------------------------------------------------------------------- captioning
def _clean_words(text: str, max_words: int) -> str:
    words = " ".join(str(text).replace("|", "/").split()).split(" ")
    out = " ".join(words[:max_words]).strip()
    return out.rstrip(",;:") if out else ""


def _as_int(value: Any, lo: int, hi: int) -> int:
    try:
        v = round(float(value))
    except (TypeError, ValueError, OverflowError):
        return lo
    return max(lo, min(hi, v))


def format_caption(answer: dict[str, Any]) -> str | None:
    """``"<caption> | people:<n> | action:<k>/10 | <elements>"`` or ``None`` if the caption is empty."""
    caption = _clean_words(answer.get("caption", ""), MAX_CAPTION_WORDS)
    if not caption:
        return None
    people = _as_int(answer.get("people"), 0, 999)
    action = _as_int(answer.get("action"), 0, 10)
    raw_elements = answer.get("elements")
    elements: list[str] = []
    if isinstance(raw_elements, list):
        for e in raw_elements:
            name = _clean_words(str(e), 4).lower().replace(",", " ")
            if name and name not in elements:
                elements.append(name)
            if len(elements) >= MAX_ELEMENTS:
                break
    return f"{caption} | people:{people} | action:{action}/10 | {', '.join(elements) if elements else 'none'}"


async def caption_keyframes(
    times: list[float],
    paths: list[Path],
    llm: LLMClient,
    model: str,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    *,
    skip_duplicates: bool = True,
) -> VisionCaptions:
    """Caption each keyframe with the multimodal model. Progress = frames processed / total.

    Near-duplicate frames (``plan_captions``) are not sent to the model: close ones are dropped, distant ones
    reuse the original's caption. Unreadable frames and unusable answers for a single frame
    (``LLM_BAD_RESPONSE``) are skipped with a warning; Ollama being down / the model missing propagate (the stage
    decides how to recover).
    """
    if len(times) != len(paths):
        raise AppError(ErrorCode.VALIDATION, f"times ({len(times)}) and paths ({len(paths)}) differ in length")
    total = len(paths)
    plan = plan_captions(times, paths) if skip_duplicates else [None] * total
    texts: dict[int, str] = {}
    captions: list[KeyframeCaption] = []
    skipped = dropped_dups = reused = vlm_calls = 0
    started = time.monotonic()
    for i, (t, path) in enumerate(zip(times, paths, strict=True)):
        if token is not None:
            token.raise_if_cancelled()
        orig = plan[i]
        if orig is not None:
            if abs(t - times[orig]) < DUP_DROP_WINDOW_S or orig not in texts:
                dropped_dups += 1
            else:
                reused += 1
                captions.append(KeyframeCaption(id=len(captions), t=round(t, 3), path=str(path), caption=texts[orig]))
            progress((i + 1) / total, f"Describing keyframes ({i + 1}/{total})")
            continue
        try:
            image = path.read_bytes()
        except OSError as exc:
            skipped += 1
            log.warning("keyframe unreadable", extra=ctx(path=str(path), error=str(exc)))
            progress((i + 1) / total, f"Describing keyframes ({i + 1}/{total})")
            continue
        try:
            vlm_calls += 1
            answer = await llm.chat_json(
                model, CAPTION_SYSTEM, CAPTION_USER, CAPTION_SCHEMA, images=[image], temperature=0.1, token=token
            )
        except AppError as exc:
            if exc.code != ErrorCode.LLM_BAD_RESPONSE:
                raise
            skipped += 1
            log.warning("keyframe caption unusable", extra=ctx(t=t, error=exc.message))
        else:
            text = format_caption(answer)
            if text is None:
                skipped += 1
                log.warning("keyframe caption empty", extra=ctx(t=t))
            else:
                texts[i] = text
                captions.append(KeyframeCaption(id=len(captions), t=round(t, 3), path=str(path), caption=text))
        progress((i + 1) / total, f"Describing keyframes ({i + 1}/{total})")
    if total == 0:
        progress(1.0, "Describing keyframes")
    elapsed = time.monotonic() - started
    log.info(
        "keyframes captioned",
        extra=ctx(model=model, frames=total, vlm_calls=vlm_calls, captions=len(captions), skipped=skipped,
                  duplicates_dropped=dropped_dups, duplicates_reused=reused, seconds=round(elapsed, 2),
                  seconds_per_call=round(elapsed / vlm_calls, 2) if vlm_calls else None),
    )
    return VisionCaptions(model=model, captions=captions)
