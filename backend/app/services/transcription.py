"""TranscriptionService: mlx-whisper in a cancellable subprocess + hallucination-aware post-processing.

The heavy work runs in ``app.services.transcription_worker`` (``sys.executable -m ...``) so that:
- cancellation kills the whole process group immediately (registered on the ``CancelToken``);
- Metal/GPU memory used by Whisper is released as soon as the process exits;
- progress is real: the worker reports the fraction of mel frames decoded by mlx-whisper.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.config import BACKEND_DIR
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.paths import atomic_write_text
from app.core.proc import CancelToken, ProgressFn, kill_process_group, noop_progress
from app.logging_setup import ctx
from app.schemas.analysis import AudioSignals, Segment, SilenceInterval, Transcript, Word
from app.services.audio import compute_audio_signals, wav_info
from app.services.hallucination import filter_segments, has_internal_loop, normalize_text

log = logging.getLogger(__name__)

WORKER_MODULE = "app.services.transcription_worker"
WHISPER_SAMPLE_RATE = 16_000

# Post-processing
REPEAT_RUN_DROP = 3  # identical consecutive segments: a run this long is a decoding loop → keep the first
# Bump when build_transcript's filtering changes: cached transcripts are rebuilt from the cached raw Whisper output.
POSTPROCESS_VERSION = 2
RAW_FORMAT_VERSION = 1


# --------------------------------------------------------------------------- model availability
def is_model_available(model: str) -> bool:
    """True if ``model`` (local dir or HF repo id) can be loaded without network access."""
    path = Path(model).expanduser()
    if path.is_dir():
        return (path / "config.json").is_file() and (
            (path / "weights.safetensors").is_file() or (path / "weights.npz").is_file()
        )
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:  # pragma: no cover - dependency of mlx-whisper
        return False

    def _cached(filename: str) -> bool:
        try:
            res = try_to_load_from_cache(repo_id=model, filename=filename)
        except Exception as exc:  # invalid repo id etc.
            log.debug("hf cache lookup failed", extra=ctx(model=model, file=filename, error=str(exc)))
            return False
        return isinstance(res, str) and Path(res).is_file()

    return _cached("config.json") and (_cached("weights.safetensors") or _cached("weights.npz"))


# --------------------------------------------------------------------------- subprocess
def _worker_command(args: dict[str, Any]) -> list[str]:
    """Command line of the worker (kept separate so tests can substitute a fake worker)."""
    return [sys.executable, "-m", WORKER_MODULE, json.dumps(args)]


def _normalize_language(language: str | None) -> str | None:
    if not language:
        return None
    lang = language.strip().lower()
    if lang in {"", "auto", "detect", "none"}:
        return None
    return re.split(r"[-_]", lang, maxsplit=1)[0]


def _run_worker(
    args: dict[str, Any],
    *,
    offline: bool,
    token: CancelToken | None,
    progress: ProgressFn,
    downloading: bool,
) -> None:
    if token:
        token.raise_if_cancelled()
    cmd = _worker_command(args)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("TOKENIZERS_PARALLELISM", "false")
    if offline:
        env["HF_HUB_OFFLINE"] = "1"  # model is cached: never touch the network
    stderr_tail: deque[str] = deque(maxlen=80)
    error_line: str | None = None
    done = False
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BACKEND_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
            env=env,
        )
    except OSError as exc:
        raise AppError(
            ErrorCode.TRANSCRIPTION_FAILED,
            f"Could not start the transcription worker: {exc}",
            recoverable=True,
        ) from exc
    if token:
        token.register(proc.pid)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())

    t = threading.Thread(target=_drain_stderr, name="whisper-stderr", daemon=True)
    t.start()
    last_frac = 0.0
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if line.startswith("PROGRESS "):
                try:
                    frac = float(line.split(" ", 1)[1])
                except ValueError:
                    continue
                frac = max(last_frac, min(1.0, max(0.0, frac)))
                last_frac = frac
                progress(frac, "Transcribing")
            elif line == "STATUS loading_model":
                progress(0.0, "Downloading Whisper model…" if downloading else "Loading Whisper model…")
            elif line == "STATUS transcribing":
                progress(0.0, "Transcribing")
            elif line.startswith("ERROR "):
                error_line = line[len("ERROR ") :]
            elif line == "DONE":
                done = True
        rc = proc.wait()
    finally:
        if proc.poll() is None:  # parent-side failure (e.g. progress callback raised): never leak the worker
            kill_process_group(proc.pid)
            proc.wait()
        if token:
            token.unregister(proc.pid)
        t.join(timeout=2)

    if token and token.cancelled:
        raise CancelledError()
    if rc != 0 or not done:
        tail = "\n".join(stderr_tail)
        reason = error_line or (tail.splitlines()[-1] if tail else f"worker exited with code {rc}")
        log.error("transcription worker failed", extra=ctx(exit_code=rc, reason=reason, stderr=tail[-2000:]))
        raise AppError(
            ErrorCode.TRANSCRIPTION_FAILED,
            f"Transcription failed: {reason}",
            recoverable=True,
            details={"exit_code": rc, "stderr": tail[-4000:]},
        )


def _load_raw_cache(path: Path, model: str, lang: str | None) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (not isinstance(raw, dict) or raw.get("raw_format") != RAW_FORMAT_VERSION or raw.get("model") != model
            or raw.get("requested_language") != lang or not isinstance(raw.get("segments"), list)):
        return None
    return raw


def transcribe(
    wav: Path,
    model: str,
    language: str | None,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    *,
    audio_signals: AudioSignals | None = None,
    raw_cache: Path | None = None,
) -> Transcript:
    """Transcribe a 16 kHz mono WAV with word timestamps. Speech-less audio → Transcript without segments.

    ``audio_signals`` (optional) provides the loudness envelope and silences used to discard hallucinated
    segments; when omitted they are computed from ``wav`` (a fast streamed pass).
    ``raw_cache`` (optional) stores the raw Whisper output, so changes to the post-processing (hallucination
    filter) never require running Whisper again.
    """
    info = wav_info(wav)
    if info.sample_rate != WHISPER_SAMPLE_RATE or info.channels != 1 or info.sample_width != 2:
        raise AppError(
            ErrorCode.INVALID_MEDIA,
            f"Transcription expects 16 kHz mono 16-bit WAV (got {info.sample_rate} Hz, "
            f"{info.channels} ch, {info.sample_width * 8}-bit)",
            details={"path": str(wav)},
        )
    lang = _normalize_language(language)
    duration = info.duration
    if info.frames == 0:
        return Transcript(model=model, language=lang, duration=0.0, segments=[])

    if token:
        token.raise_if_cancelled()
    t0 = time.monotonic()
    raw = _load_raw_cache(raw_cache, model, lang) if raw_cache is not None and raw_cache.is_file() else None
    from_cache = raw is not None
    if raw is None:
        available = is_model_available(model)
        if not available:
            log.info("whisper model not in local cache, the worker will download it", extra=ctx(model=model))
            progress(0.0, "Downloading Whisper model…")
        with tempfile.TemporaryDirectory(prefix="clipper-whisper-") as td:
            out = Path(td) / "result.json"
            args = {"audio": str(wav.resolve()), "model": model, "language": lang, "output": str(out)}
            _run_worker(args, offline=available, token=token, progress=progress, downloading=not available)
            try:
                raw = json.loads(out.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AppError(
                    ErrorCode.TRANSCRIPTION_FAILED,
                    f"Transcription worker produced no readable result: {exc}",
                    recoverable=True,
                ) from exc
        if raw_cache is not None and isinstance(raw, dict):
            raw = {**raw, "raw_format": RAW_FORMAT_VERSION, "model": model, "requested_language": lang}
            try:
                atomic_write_text(raw_cache, json.dumps(raw, ensure_ascii=False))
            except OSError as exc:  # the cache is an optimization only
                log.warning("could not cache raw whisper output", extra=ctx(path=str(raw_cache), error=str(exc)))
    assert raw is not None
    whisper_s = time.monotonic() - t0

    if token:
        token.raise_if_cancelled()
    signals = audio_signals if audio_signals is not None else compute_audio_signals(wav, token)
    transcript = build_transcript(raw, model=model, duration=duration, audio=signals)
    log.info(
        "transcription finished",
        extra=ctx(
            wav=str(wav),
            model=model,
            language=transcript.language,
            duration=round(duration, 2),
            raw_segments=len(raw.get("segments", [])),
            segments=len(transcript.segments),
            words=sum(len(s.words) for s in transcript.segments),
            raw_from_cache=from_cache,
            seconds=round(whisper_s, 2),
            realtime_factor=round(duration / whisper_s, 1) if whisper_s > 0 and not from_cache else None,
        ),
    )
    progress(1.0, "Transcribing")
    return transcript


# --------------------------------------------------------------------------- post-processing
def _f(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _collapse_repeat_runs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Runs of >= REPEAT_RUN_DROP consecutive segments with identical text keep only their first segment."""
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(items):
        j = i + 1
        while j < len(items) and items[j]["_norm"] == items[i]["_norm"]:
            j += 1
        run = j - i
        if run >= REPEAT_RUN_DROP:
            out.append(items[i])
            log.debug("dropping repeated segment loop", extra=ctx(text=items[i]["_norm"][:80], repeats=run))
        else:
            out.extend(items[i:j])
        i = j
    return out


def _build_words(raw_words: Iterable[dict[str, Any]], seg_start: float, seg_end: float) -> list[Word]:
    words: list[Word] = []
    prev_end = seg_start
    for w in raw_words:
        text = str(w.get("word") or "")
        if not text.strip():
            continue
        ws, we = _f(w.get("start")), _f(w.get("end"))
        ws = seg_start if ws is None else ws
        we = ws if we is None else we
        ws = min(max(ws, seg_start, prev_end), seg_end)
        we = min(max(we, ws), seg_end)
        prob = _f(w.get("probability"))
        words.append(
            Word(
                start=round(ws, 3),
                end=round(we, 3),
                text=text,
                probability=round(prob, 4) if prob is not None else None,
            )
        )
        prev_end = we
    return words


def build_transcript(
    raw: dict[str, Any],
    *,
    model: str,
    duration: float,
    silences: list[SilenceInterval] | None = None,
    audio: AudioSignals | None = None,
) -> Transcript:
    """Turn raw mlx-whisper output into a clean ``Transcript``.

    Drops likely hallucinations (see :mod:`app.services.hallucination`: decoding confidence, known phrases,
    script mismatches, context and audio evidence from ``audio`` / ``silences``), collapses decoding loops,
    clamps word times inside their segment, enforces monotonic non-overlapping times within ``[0, duration]``,
    strips empty words/segments and renumbers segment ids.
    """
    dur = max(0.0, float(duration))
    dropped: dict[str, int] = {}
    raw_segments = sorted(
        (s for s in raw.get("segments", []) or [] if isinstance(s, dict)),
        key=lambda s: _f(s.get("start")) or 0.0,
    )
    timed: list[tuple[dict[str, Any], float, float]] = []
    for seg in raw_segments:
        start, end = _f(seg.get("start")), _f(seg.get("end"))
        if start is None or end is None:
            dropped["no_times"] = dropped.get("no_times", 0) + 1
            continue
        start = min(max(0.0, start), dur)
        end = min(max(start, end), dur)
        timed.append((seg, start, end))
    language = raw.get("language")
    result = filter_segments(timed, language=str(language) if language else None, duration=dur, audio=audio,
                             silences=silences)
    for reason, n in result.dropped.items():
        dropped[reason] = dropped.get(reason, 0) + n
    kept: list[dict[str, Any]] = []
    for i in result.kept:
        seg, start, end = timed[i]
        kept.append({**seg, "_start": start, "_end": end, "_norm": normalize_text(str(seg.get("text") or ""))})

    before = len(kept)
    kept = _collapse_repeat_runs(kept)
    if before - len(kept):
        dropped["repeat_loop"] = before - len(kept)

    segments: list[Segment] = []
    prev_end = 0.0
    for seg in kept:
        start, end = seg["_start"], seg["_end"]
        if start < prev_end:
            if end <= prev_end:  # fully inside the previous segment in time → duplicate decoding
                dropped["overlap"] = dropped.get("overlap", 0) + 1
                continue
            start = prev_end
        words = _build_words(seg.get("words") or [], start, end)
        text = " ".join(str(seg.get("text") or "").split())
        alp, nsp = _f(seg.get("avg_logprob")), _f(seg.get("no_speech_prob"))
        segments.append(
            Segment(
                id=len(segments),
                start=round(start, 3),
                end=round(end, 3),
                text=text,
                words=words,
                avg_logprob=round(alp, 4) if alp is not None else None,
                no_speech_prob=round(nsp, 4) if nsp is not None else None,
            )
        )
        prev_end = end

    if dropped:
        log.info("transcript post-processing dropped segments",
                 extra=ctx(model=model, **dropped, details=result.details[:30]))
    return Transcript(
        model=model,
        language=str(language) if language else None,
        duration=round(dur, 3),
        segments=segments,
    )


__all__ = [
    "POSTPROCESS_VERSION",
    "build_transcript",
    "has_internal_loop",
    "is_model_available",
    "normalize_text",
    "transcribe",
]
