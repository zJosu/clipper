"""mlx-whisper transcription worker, run as a subprocess by ``app.services.transcription``.

Usage::

    python -m app.services.transcription_worker '{"audio": "...wav", "model": "...", "language": null,
                                                 "output": "...json"}'

Line protocol on stdout (everything else Whisper prints is redirected to stderr):

    STATUS loading_model      model is being loaded (and downloaded if missing from the HF cache)
    STATUS transcribing       mel spectrogram ready, decoding started
    PROGRESS 0.4213           fraction of mel frames decoded (from mlx-whisper's own tqdm updates)
    ERROR <message>           fatal error (process exits with code 1)
    DONE                      result JSON written to ``output``

Running Whisper in its own process isolates its Metal/GPU memory: everything is freed when it exits.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
import threading
import time
import traceback
import wave
from pathlib import Path
from typing import Any, TextIO

import numpy as np

SAMPLE_RATE = 16_000
CACHE_LIMIT_MB = 256

_proto: TextIO = sys.stdout


def emit(line: str) -> None:
    _proto.write(line + "\n")
    _proto.flush()


class ProgressBar:
    """Drop-in replacement for the ``tqdm.tqdm`` used inside ``mlx_whisper.transcribe``.

    mlx-whisper creates ``tqdm(total=content_frames, unit="frames")`` and calls ``update(n_frames)`` after each
    decoded 30 s window, so ``n / total`` is the real fraction of audio processed.
    """

    def __init__(self, *args: Any, total: int | float | None = None, **kwargs: Any) -> None:
        self.total = float(total or 0)
        self.n = 0.0
        self._last = -1.0

    def __enter__(self) -> ProgressBar:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def update(self, n: int | float = 1) -> None:
        self.n += float(n)
        self._report()

    def _report(self) -> None:
        if self.total <= 0:
            return
        frac = max(0.0, min(1.0, self.n / self.total))
        if frac - self._last >= 0.0005 or (frac >= 1.0 and self._last < 1.0):
            self._last = frac
            emit(f"PROGRESS {frac:.4f}")

    def close(self) -> None:
        return None

    def set_description(self, *args: Any, **kwargs: Any) -> None:
        return None

    def refresh(self) -> None:
        return None


class _TqdmShim:
    tqdm = ProgressBar


def load_wav_float32(path: Path) -> np.ndarray:
    """Read a 16 kHz mono 16-bit PCM WAV as float32 in [-1, 1] (what Whisper consumes)."""
    with wave.open(str(path), "rb") as wf:
        sr, ch, width, frames = wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes()
        if sr != SAMPLE_RATE or ch != 1 or width != 2:
            raise ValueError(
                f"expected 16 kHz mono 16-bit WAV, got {sr} Hz, {ch} channel(s), {width * 8}-bit"
            )
        out = np.empty(frames, dtype=np.float32)
        pos = 0
        block = SAMPLE_RATE * 60
        while True:
            raw = wf.readframes(block)
            if not raw:
                break
            chunk = np.frombuffer(raw, dtype="<i2")
            out[pos : pos + chunk.size] = chunk.astype(np.float32) / 32768.0
            pos += chunk.size
    return out[:pos]


def _clean(value: Any) -> Any:
    """Convert numpy scalars / mx arrays to JSON-serializable Python values."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    if isinstance(value, np.generic):
        return value.item()
    if hasattr(value, "item") and callable(value.item):
        try:
            return value.item()
        except (TypeError, ValueError):
            return str(value)
    return value


def run(args: dict[str, Any]) -> None:
    audio_path = Path(args["audio"])
    output = Path(args["output"])
    model = str(args["model"])
    language = args.get("language") or None

    emit("STATUS loading_model")
    import mlx.core as mx
    import mlx_whisper

    # MLX keeps freed Metal buffers in a cache that grows with the audio length (measured on a 36-min file:
    # 5.4-6.2 GB peak footprint by default vs 2.7 GB with a 256 MB cache limit, no measurable slowdown).
    mx.set_cache_limit(int(args.get("cache_limit_mb", CACHE_LIMIT_MB)) * 1024 * 1024)

    transcribe_mod = importlib.import_module("mlx_whisper.transcribe")
    transcribe_mod.tqdm = _TqdmShim  # type: ignore[attr-defined]
    # Load (and download if needed) the model before decoding so STATUS reflects reality.
    transcribe_mod.ModelHolder.get_model(model, _dtype())

    audio = load_wav_float32(audio_path)
    duration = audio.size / SAMPLE_RATE
    emit("STATUS transcribing")
    emit("PROGRESS 0.0000")

    kwargs: dict[str, Any] = {
        "path_or_hf_repo": model,
        "word_timestamps": True,
        "language": language,
        "condition_on_previous_text": False,
        "verbose": False,
        "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
        "compression_ratio_threshold": 2.4,
        "logprob_threshold": -1.0,
        "no_speech_threshold": 0.6,
    }
    if "hallucination_silence_threshold" in inspect.signature(mlx_whisper.transcribe).parameters:
        kwargs["hallucination_silence_threshold"] = 2.0
    result = mlx_whisper.transcribe(audio, **kwargs)

    segments = []
    for seg in result.get("segments", []):
        segments.append(
            {
                "start": seg.get("start"),
                "end": seg.get("end"),
                "text": seg.get("text", ""),
                "avg_logprob": seg.get("avg_logprob"),
                "no_speech_prob": seg.get("no_speech_prob"),
                "compression_ratio": seg.get("compression_ratio"),
                "temperature": seg.get("temperature"),
                "words": [
                    {
                        "word": w.get("word", ""),
                        "start": w.get("start"),
                        "end": w.get("end"),
                        "probability": w.get("probability"),
                    }
                    for w in seg.get("words", []) or []
                ],
            }
        )
    payload = _clean(
        {
            "language": result.get("language") or language,
            "duration": duration,
            "model": model,
            "segments": segments,
        }
    )
    tmp = output.with_name(output.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, output)
    emit("PROGRESS 1.0000")
    emit("DONE")


def _dtype() -> Any:
    import mlx.core as mx

    return mx.float16


def _exit_with_parent(poll_s: float = 1.0) -> None:
    """Exit when the backend that started us dies (e.g. ``kill -9``): we run in our own session, so nothing else
    would stop an orphaned worker from holding GPU memory until the end of the transcription."""
    parent = os.getppid()

    def _watch() -> None:
        while True:
            time.sleep(poll_s)
            if os.getppid() != parent:
                sys.stderr.write("parent process exited; stopping transcription worker\n")
                os._exit(3)

    threading.Thread(target=_watch, name="parent-watchdog", daemon=True).start()


def main(argv: list[str]) -> int:
    global _proto
    if len(argv) != 2:
        sys.stderr.write("usage: python -m app.services.transcription_worker '<json args>'\n")
        return 2
    try:
        args = json.loads(argv[1])
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"invalid JSON args: {exc}\n")
        return 2
    _exit_with_parent()
    # Keep the protocol stream clean: Whisper / HF prints go to stderr.
    _proto = sys.stdout
    sys.stdout = sys.stderr
    try:
        run(args)
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        msg = f"{type(exc).__name__}: {exc}".replace("\n", " ")[:500]
        emit(f"ERROR {msg}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
