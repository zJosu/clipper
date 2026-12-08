"""Slow end-to-end tests: real mlx-whisper in the worker subprocess (needs the cached Whisper model)."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app.config import REPO_DIR, get_settings
from app.core.errors import CancelledError
from app.core.proc import CancelToken
from app.services.audio import compute_audio_signals, extract_audio
from app.services.transcription import is_model_available, transcribe

MODEL = get_settings().whisper_model
TEARS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not is_model_available(MODEL), reason=f"Whisper model {MODEL} not in the local cache"),
]

SENTENCE = "Grand Theft Auto six was revealed today. The physics look incredible."


@pytest.fixture(scope="module")
def speech_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("say") is None:
        pytest.skip("macOS `say` not available")
    d = tmp_path_factory.mktemp("speech")
    aiff = d / "speech.aiff"
    subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), SENTENCE], check=True)
    # 1.5 s of leading silence + speech + 2 s trailing silence, as a container with audio
    padded = d / "speech.m4a"
    subprocess.run(
        [get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(aiff),
         "-af", "adelay=1500:all=1,apad=pad_dur=2", "-c:a", "aac", str(padded)],
        check=True,
    )
    return extract_audio(padded, d / "audio_16k.wav", 7.0, None)


def test_transcribe_synthetic_speech(speech_wav: Path) -> None:
    events: list[tuple[float, str]] = []
    t0 = time.monotonic()
    tr = transcribe(speech_wav, MODEL, None, CancelToken(), lambda f, m: events.append((f, m)))
    elapsed = time.monotonic() - t0
    print(f"\nwhisper synthetic speech: {elapsed:.2f}s for {tr.duration:.2f}s of audio")

    assert tr.language == "en"
    assert "physics" in tr.text.lower()
    assert "revealed" in tr.text.lower()
    words = [w for s in tr.segments for w in s.words]
    assert len(words) >= 8
    prev = 0.0
    for w in words:
        assert w.start <= w.end
        assert w.start >= prev - 1e-6
        prev = w.end
    # speech starts after the 1.5 s pad, ends before the trailing silence
    assert words[0].start >= 1.0
    assert words[-1].end <= tr.duration
    physics = next(w for w in words if "physics" in w.text.lower())
    assert 2.5 < physics.start < tr.duration
    fracs = [f for f, m in events if m == "Transcribing"]
    assert fracs and fracs[-1] == 1.0 and fracs == sorted(fracs)


def test_transcribe_silence_is_empty(tmp_path: Path) -> None:
    wav = tmp_path / "silence.wav"
    subprocess.run(
        [get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "anullsrc=r=16000:cl=mono", "-t", "12", "-c:a", "pcm_s16le", str(wav)],
        check=True,
    )
    tr = transcribe(wav, MODEL, None, None)
    assert tr.segments == []
    assert not tr.has_speech


@pytest.mark.skipif(not TEARS.exists(), reason="test media not downloaded")
def test_transcribe_dialogue_slice_progress_and_cancel(tmp_path: Path) -> None:
    """90 s of real dialogue: several real progress updates; then a cancel mid-decoding is fast."""
    clip = tmp_path / "slice.wav"
    subprocess.run(
        [get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-ss", "100", "-t", "90",
         "-i", str(TEARS), "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(clip)],
        check=True,
    )
    sig = compute_audio_signals(clip)
    events: list[tuple[float, str]] = []
    t0 = time.monotonic()
    tr = transcribe(clip, MODEL, "en", None, lambda f, m: events.append((f, m)), audio_signals=sig)
    elapsed = time.monotonic() - t0
    print(f"\nwhisper 90s dialogue: {elapsed:.2f}s, {len(tr.segments)} segments")
    assert tr.has_speech
    fracs = sorted({round(f, 3) for f, m in events if m == "Transcribing"})
    assert len(fracs) >= 3  # 30 s windows → intermediate progress values
    assert [s.id for s in tr.segments] == list(range(len(tr.segments)))
    assert all(a.end <= b.start + 1e-6 for a, b in zip(tr.segments, tr.segments[1:], strict=False))

    # cancellation while the GPU is busy decoding
    token = CancelToken()
    decoding = threading.Event()

    def on_progress(frac: float, msg: str) -> None:
        if msg == "Transcribing" and frac > 0:
            decoding.set()

    box: dict[str, BaseException | None] = {"exc": None}

    def run() -> None:
        try:
            transcribe(clip, MODEL, "en", token, on_progress, audio_signals=sig)
        except BaseException as exc:
            box["exc"] = exc

    th = threading.Thread(target=run)
    th.start()
    assert decoding.wait(120)
    t1 = time.monotonic()
    token.cancel()
    th.join(15)
    assert not th.is_alive()
    assert isinstance(box["exc"], CancelledError)
    assert time.monotonic() - t1 < 5.0
