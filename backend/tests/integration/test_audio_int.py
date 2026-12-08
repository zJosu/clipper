"""Integration tests for app.services.audio with real FFmpeg (synthetic lavfi media + optional test media)."""

from __future__ import annotations

import math
import subprocess
import time
import wave
from pathlib import Path

import pytest

from app.config import REPO_DIR, get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.services.audio import (
    compute_audio_signals,
    compute_waveform,
    extract_audio,
    has_audio_stream,
    wav_info,
)

pytestmark = pytest.mark.integration

TEARS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"


def ffmpeg(*args: str) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def av_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """8 s 48 kHz stereo video: tone 0-3 s, silence 3-5 s, tone 5-8 s."""
    out = tmp_path_factory.mktemp("media") / "av.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
        "-filter_complex", "[1:a]volume=enable='between(t,3,5)':volume=0,aformat=channel_layouts=stereo[a]",
        "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
        str(out),
    )  # fmt: skip
    return out


@pytest.fixture(scope="module")
def video_only(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("media") / "v.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2", "-c:v", "libx264",
           "-preset", "ultrafast", str(out))
    return out


def test_extract_audio_format_progress_and_signals(av_video: Path, tmp_path: Path) -> None:
    events: list[float] = []
    out = extract_audio(av_video, tmp_path / "cache" / "audio_16k.wav", 8.0, CancelToken(),
                        lambda f, _m: events.append(f))
    assert out.exists()
    assert not list(out.parent.glob(".*partial"))
    with wave.open(str(out), "rb") as wf:
        assert wf.getframerate() == 16_000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getnframes() / 16_000 == pytest.approx(8.0, abs=0.1)
    assert events and events[-1] == 1.0
    assert events == sorted(events)

    sig = compute_audio_signals(out)
    assert len(sig.silences) == 1
    assert sig.silences[0].start == pytest.approx(3.0, abs=0.15)
    assert sig.silences[0].end == pytest.approx(5.0, abs=0.15)
    wfm = compute_waveform(out, peaks_per_second=20)
    assert len(wfm.peaks) == pytest.approx(160, abs=2)
    assert max(wfm.peaks[70:90]) < 0.01 < max(wfm.peaks[:50])


def test_no_audio_stream(video_only: Path, tmp_path: Path) -> None:
    assert not has_audio_stream(video_only)
    with pytest.raises(AppError) as ei:
        extract_audio(video_only, tmp_path / "a.wav", 2.0, None)
    assert ei.value.code == ErrorCode.NO_AUDIO_STREAM
    assert not (tmp_path / "a.wav").exists()


def test_invalid_media(tmp_path: Path) -> None:
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"\0" * 1024)
    with pytest.raises(AppError) as ei:
        extract_audio(bad, tmp_path / "a.wav", 1.0, None)
    assert ei.value.code == ErrorCode.INVALID_MEDIA


@pytest.mark.skipif(not TEARS.exists(), reason="test media not downloaded")
def test_extract_cancellation_on_real_media(tmp_path: Path) -> None:
    token = CancelToken()
    out = tmp_path / "a.wav"

    def on_progress(frac: float, _m: str) -> None:
        if frac > 0.05:
            token.cancel()

    t0 = time.monotonic()
    with pytest.raises(CancelledError):
        extract_audio(TEARS, out, 734.0, token, on_progress)
    assert time.monotonic() - t0 < 30
    assert not out.exists()
    assert not list(tmp_path.glob(".*partial"))


@pytest.mark.skipif(not TEARS.exists(), reason="test media not downloaded")
def test_signals_on_dialogue_slice(tmp_path: Path) -> None:
    clip = tmp_path / "slice.mkv"
    ffmpeg("-ss", "60", "-t", "60", "-i", str(TEARS), "-map", "0:a:0", "-c", "copy", str(clip))
    wav = extract_audio(clip, tmp_path / "a.wav", 60.0, None)
    t0 = time.monotonic()
    sig = compute_audio_signals(wav)
    elapsed = time.monotonic() - t0
    assert len(sig.rms_db) == math.ceil(wav_info(wav).duration * 10 - 1e-9)
    assert len(sig.rms_db) == pytest.approx(600, abs=15)  # stream copy cuts on packet boundaries
    assert -60 < sig.mean_db < 0
    assert sig.peak_db >= sig.mean_db
    assert sig.peaks == sorted(sig.peaks)
    assert all(b - a >= 3.0 - 0.2 for a, b in zip(sig.peaks, sig.peaks[1:], strict=False))
    assert elapsed < 2.0
