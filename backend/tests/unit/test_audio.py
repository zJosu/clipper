"""Unit tests for app.services.audio on synthetic WAV files (no ffmpeg needed)."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.analysis import SilenceInterval
from app.services import audio as audio_mod
from app.services.audio import (
    compute_audio_signals,
    compute_waveform,
    detect_peaks,
    detect_silences,
    silence_coverage,
)

SR = 16_000


def write_wav(path: Path, samples: np.ndarray, sr: int = SR, channels: int = 1) -> Path:
    data = np.clip(np.round(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(data.tobytes())
    return path


def tone(seconds: float, amp: float = 0.5, freq: float = 440.0, sr: int = SR) -> np.ndarray:
    t = np.arange(round(seconds * sr)) / sr
    return amp * np.sin(2 * np.pi * freq * t)


def silence(seconds: float, sr: int = SR) -> np.ndarray:
    return np.zeros(round(seconds * sr))


def test_silences_detected_at_right_times(tmp_path: Path) -> None:
    sig = np.concatenate([tone(2.0), silence(1.0), tone(2.0), silence(0.2), tone(1.8), silence(1.5)])
    wav = write_wav(tmp_path / "gaps.wav", sig)
    res = compute_audio_signals(wav)

    assert res.sample_rate == 10.0
    assert len(res.rms_db) == 85  # 8.5 s at 10 Hz
    assert len(res.silences) == 2  # the 0.2 s gap is too short
    s1, s2 = res.silences
    assert s1.start == pytest.approx(2.0, abs=0.11) and s1.end == pytest.approx(3.0, abs=0.11)
    assert s2.start == pytest.approx(7.0, abs=0.11) and s2.end == pytest.approx(8.5, abs=0.01)
    # silent windows are floored at -90 dBFS; tone windows at 20*log10(0.5/sqrt(2))
    assert min(res.rms_db) == -90.0
    assert res.peak_db == pytest.approx(20 * math.log10(0.5 / math.sqrt(2)), abs=0.1)
    assert res.peak_db > res.mean_db


def test_mean_db_is_power_mean(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "t.wav", tone(3.0, amp=0.25))
    res = compute_audio_signals(wav)
    assert res.mean_db == pytest.approx(20 * math.log10(0.25 / math.sqrt(2)), abs=0.05)
    assert res.silences == []
    assert res.peaks == []  # constant level → nothing salient


def test_peaks_on_loud_bursts(tmp_path: Path) -> None:
    rng = np.random.default_rng(0)
    total = 70.0
    base = rng.normal(0.0, 0.02, round(total * SR))  # ≈ -34 dBFS bed
    for t_burst in (10.0, 30.0, 31.5, 50.0):  # 31.5 is within 3 s of 30 → merged
        i = round(t_burst * SR)
        base[i : i + SR // 2] += tone(0.5, amp=0.4)
    wav = write_wav(tmp_path / "bursts.wav", base)
    res = compute_audio_signals(wav)
    assert len(res.peaks) == 3
    assert res.peaks == sorted(res.peaks)
    for got, want in zip(res.peaks, (10.25, 30.25, 50.25), strict=True):
        assert got == pytest.approx(want, abs=1.0)
    assert res.silences == []


def test_chunked_processing_matches_direct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(1)
    sig = rng.normal(0, 0.1, 3 * SR + 777) * np.linspace(0.05, 1.0, 3 * SR + 777)
    wav = write_wav(tmp_path / "n.wav", sig)
    ref = compute_audio_signals(wav)
    ref_wf = compute_waveform(wav, peaks_per_second=50)
    monkeypatch.setattr(audio_mod, "_CHUNK_SECONDS", 0.137)  # many odd-sized chunks → exercises carry-over
    res = compute_audio_signals(wav)
    wf = compute_waveform(wav, peaks_per_second=50)
    assert res.rms_db == ref.rms_db
    assert res.mean_db == ref.mean_db
    assert wf.peaks == ref_wf.peaks

    # direct computation of the envelope
    ints = np.clip(np.round(sig * 32767.0), -32768, 32767)
    hop = SR // 10
    n = math.ceil(ints.size / hop)
    direct = []
    for k in range(n):
        w = ints[k * hop : (k + 1) * hop]
        direct.append(max(-90.0, 10 * math.log10(float(np.mean(w * w)) / 32768.0**2)))
    assert np.allclose(res.rms_db, direct, atol=0.01)


def test_waveform_buckets(tmp_path: Path) -> None:
    sig = np.concatenate([tone(1.0, amp=0.8), silence(1.0), tone(0.51, amp=0.2)])
    wav = write_wav(tmp_path / "w.wav", sig)
    wf = compute_waveform(wav, peaks_per_second=50)
    assert wf.peaks_per_second == 50
    assert wf.duration == pytest.approx(2.51, abs=1e-3)
    assert len(wf.peaks) == math.ceil(2.51 * 50)
    assert all(0.0 <= p <= 1.0 for p in wf.peaks)
    assert max(wf.peaks[:50]) == pytest.approx(0.8, abs=0.01)
    assert max(wf.peaks[50:100]) == 0.0
    assert max(wf.peaks[100:]) == pytest.approx(0.2, abs=0.01)


def test_stereo_is_downmixed(tmp_path: Path) -> None:
    mono = tone(1.0, amp=0.5)
    stereo = np.stack([mono, mono], axis=1).reshape(-1)
    wav = write_wav(tmp_path / "s.wav", stereo, channels=2)
    res = compute_audio_signals(wav)
    assert len(res.rms_db) == 10
    assert res.mean_db == pytest.approx(20 * math.log10(0.5 / math.sqrt(2)), abs=0.05)


def test_empty_wav(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "e.wav", np.zeros(0))
    res = compute_audio_signals(wav)
    assert res.rms_db == [] and res.silences == [] and res.peaks == []
    assert res.mean_db == -90.0
    wf = compute_waveform(wav)
    assert wf.peaks == [] and wf.duration == 0.0


def test_invalid_wav_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not a wav file at all")
    with pytest.raises(AppError) as ei:
        compute_audio_signals(bad)
    assert ei.value.code == ErrorCode.INVALID_MEDIA
    with pytest.raises(AppError) as ei2:
        compute_waveform(tmp_path / "missing.wav")
    assert ei2.value.code == ErrorCode.INVALID_MEDIA


def test_cancellation(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "c.wav", tone(2.0))
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        compute_audio_signals(wav, token)
    with pytest.raises(CancelledError):
        compute_waveform(wav, token=token)


def test_detect_silences_helper() -> None:
    env = np.array([-20.0] * 5 + [-80.0] * 4 + [-20.0] * 3 + [-80.0] * 3 + [-20.0])
    out = detect_silences(env, 10.0, -50.0, 0.35, duration=1.6)
    assert out == [SilenceInterval(start=0.5, end=0.9)]


def test_detect_peaks_min_distance_keeps_strongest() -> None:
    env = np.full(600, -40.0)
    env[100:105] = -20.0  # weaker
    env[120:125] = -10.0  # stronger, 2 s later → wins
    env[400:405] = -15.0
    peaks = detect_peaks(env, 10.0, floor_db=-60.0)
    assert len(peaks) == 2
    assert peaks[0] == pytest.approx(12.2, abs=0.5)
    assert peaks[1] == pytest.approx(40.2, abs=0.5)


def test_silence_coverage() -> None:
    sil = [SilenceInterval(start=1.0, end=2.0), SilenceInterval(start=3.0, end=4.0)]
    assert silence_coverage(0.0, 1.0, sil) == 0.0
    assert silence_coverage(1.0, 2.0, sil) == 1.0
    assert silence_coverage(1.5, 3.5, sil) == pytest.approx(0.5)
    assert silence_coverage(2.0, 2.0, sil) == 0.0
