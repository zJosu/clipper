"""AudioExtractor: 16 kHz mono WAV extraction, loudness signals (RMS envelope, silences, peaks) and waveform.

All analysis streams the WAV in fixed-size chunks (``wave`` + numpy), so memory use is independent of the
video length. Only the derived 10 Hz envelope / waveform buckets are kept in memory.
"""

from __future__ import annotations

import logging
import os
import time
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, FFmpegError
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.analysis import AudioSignals, SilenceInterval, Waveform

log = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16_000
ENVELOPE_RATE = 10.0  # envelope samples per second (100 ms windows)
DB_FLOOR = -90.0
FULL_SCALE = 32768.0

# Silence detection
SILENCE_ABS_DB = -50.0  # absolute threshold (dBFS)
SILENCE_REL_DB = 20.0  # threshold relative to the mean level
SILENCE_MIN_S = 0.35

# Peak detection
PEAK_SMOOTH_S = 1.0  # moving-average window applied to the envelope before searching local maxima
PEAK_MIN_RISE_DB = 6.0  # minimum height above the rolling median
PEAK_MEDIAN_WINDOW_S = 30.0
PEAK_MIN_DISTANCE_S = 3.0

_CHUNK_SECONDS = 10.0  # samples read per iteration


# --------------------------------------------------------------------------- extraction
def has_audio_stream(media_path: Path, token: CancelToken | None = None) -> bool:
    """True if ffprobe finds at least one audio stream in ``media_path``."""
    settings = get_settings()
    cmd = [
        settings.ffprobe_bin,
        "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        str(media_path),
    ]  # fmt: skip
    try:
        res = run_command(cmd, token=token, timeout=60)
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.FFMPEG_MISSING, f"ffprobe not found at '{settings.ffprobe_bin}'") from exc
    if res.returncode != 0:
        raise AppError(
            ErrorCode.INVALID_MEDIA,
            "Could not read the media file to look for an audio stream",
            details={"stderr": res.stderr[-2000:], "path": str(media_path)},
        )
    return bool(res.stdout.strip())


def extract_audio(
    media_path: Path,
    out_wav: Path,
    duration: float,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> Path:
    """Extract the first audio stream as 16 kHz mono PCM s16le WAV with real FFmpeg progress.

    Raises ``AppError(NO_AUDIO_STREAM)`` if the file has no audio. The output is written atomically.
    """
    if not media_path.is_file():
        raise AppError(ErrorCode.INVALID_MEDIA, f"Media file not found: {media_path}")
    if token:
        token.raise_if_cancelled()
    if not has_audio_stream(media_path, token):
        raise AppError(
            ErrorCode.NO_AUDIO_STREAM,
            "The video has no audio track",
            recoverable=False,
            details={"path": str(media_path)},
        )

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    partial = out_wav.with_name(f".{out_wav.name}.partial")
    args = [
        "-i", str(media_path),
        "-map", "0:a:0",
        "-vn", "-sn", "-dn",
        "-ac", "1",
        "-ar", str(TARGET_SAMPLE_RATE),
        "-c:a", "pcm_s16le",
        "-f", "wav",
        str(partial),
    ]  # fmt: skip
    t0 = time.monotonic()
    try:
        run_ffmpeg(args, duration=duration, token=token, progress=progress, message="Extracting audio")
    except FFmpegError as exc:
        partial.unlink(missing_ok=True)
        if "matches no streams" in str(exc.details.get("stderr", "")):
            raise AppError(ErrorCode.NO_AUDIO_STREAM, "The video has no audio track") from exc
        raise
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    os.replace(partial, out_wav)
    log.info(
        "audio extracted",
        extra=ctx(
            media=str(media_path),
            wav=str(out_wav),
            bytes=out_wav.stat().st_size,
            seconds=round(time.monotonic() - t0, 2),
        ),
    )
    return out_wav


# --------------------------------------------------------------------------- WAV streaming
class _WavInfo:
    __slots__ = ("channels", "frames", "sample_rate", "sample_width")

    def __init__(self, sample_rate: int, channels: int, sample_width: int, frames: int) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.sample_width = sample_width
        self.frames = frames

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate if self.sample_rate else 0.0


def _open_wav(wav: Path) -> wave.Wave_read:
    try:
        return wave.open(str(wav), "rb")
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, f"Audio file not found: {wav}") from exc
    except (wave.Error, EOFError) as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, f"Invalid WAV file: {exc}", details={"path": str(wav)}) from exc


def wav_info(wav: Path) -> _WavInfo:
    with _open_wav(wav) as wf:
        return _WavInfo(wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes())


def _iter_wav_chunks(
    wav: Path, chunk_frames: int, token: CancelToken | None = None
) -> Iterator[tuple[_WavInfo, NDArray[np.float64]]]:
    """Yield mono float64 chunks (int16 scale, i.e. full scale = 32768) of at most ``chunk_frames`` frames."""
    with _open_wav(wav) as wf:
        info = _WavInfo(wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes())
        if info.sample_width != 2:
            raise AppError(
                ErrorCode.INVALID_MEDIA,
                f"Unsupported WAV sample width {info.sample_width * 8} bit (expected 16-bit PCM)",
                details={"path": str(wav)},
            )
        while True:
            if token:
                token.raise_if_cancelled()
            raw = wf.readframes(chunk_frames)
            if not raw:
                break
            data = np.frombuffer(raw, dtype="<i2").astype(np.float64)
            if info.channels > 1:
                usable = (data.size // info.channels) * info.channels
                data = data[:usable].reshape(-1, info.channels).mean(axis=1)
            yield info, data


def _to_db(power: NDArray[np.float64]) -> NDArray[np.float64]:
    """Mean-square (int16 scale) → dBFS, floored."""
    with np.errstate(divide="ignore"):
        db = 10.0 * np.log10(power / (FULL_SCALE * FULL_SCALE))
    return np.maximum(db, DB_FLOOR)


# --------------------------------------------------------------------------- signals
def compute_audio_signals(wav: Path, token: CancelToken | None = None) -> AudioSignals:
    """Loudness envelope (10 Hz, dBFS), mean/peak level, silences and salient loudness peaks.

    - ``mean_db``: overall RMS level of the file (power mean) in dBFS.
    - ``peak_db``: loudest 100 ms envelope window in dBFS.
    - silences: runs below ``max(-50 dBFS, mean_db - 20)`` lasting >= 0.35 s.
    - peaks: local maxima of the 1 s-smoothed envelope >= 6 dB above a 30 s rolling median, >= 3 s apart.
    """
    t0 = time.monotonic()
    info = wav_info(wav)
    sr = info.sample_rate
    if sr <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "WAV has an invalid sample rate", details={"path": str(wav)})
    hop = max(1, round(sr / ENVELOPE_RATE))
    chunk_frames = max(hop, int(_CHUNK_SECONDS * sr) // hop * hop)

    sumsq_parts: list[NDArray[np.float64]] = []
    total_sumsq = 0.0
    total_n = 0
    carry = np.empty(0, dtype=np.float64)
    for _, data in _iter_wav_chunks(wav, chunk_frames, token):
        if carry.size:
            data = np.concatenate([carry, data])
        n_full = data.size // hop
        if n_full:
            block = data[: n_full * hop].reshape(n_full, hop)
            ss = np.einsum("ij,ij->i", block, block)
            sumsq_parts.append(ss)
            total_sumsq += float(ss.sum())
            total_n += n_full * hop
        carry = data[n_full * hop :]
    if carry.size:  # last partial window
        ss_last = float(np.dot(carry, carry))
        total_sumsq += ss_last
        total_n += carry.size
        sumsq_parts.append(np.array([ss_last], dtype=np.float64))

    counts_last = carry.size if carry.size else hop
    if not sumsq_parts:
        log.info("audio signals: empty wav", extra=ctx(wav=str(wav)))
        return AudioSignals(sample_rate=ENVELOPE_RATE, rms_db=[], mean_db=DB_FLOOR, peak_db=DB_FLOOR)

    sumsq = np.concatenate(sumsq_parts)
    counts = np.full(sumsq.size, float(hop))
    counts[-1] = float(counts_last)
    env_db = _to_db(sumsq / counts)
    mean_db = float(_to_db(np.array([total_sumsq / max(1, total_n)]))[0])
    peak_db = float(env_db.max())
    duration = total_n / sr

    silence_thr = max(SILENCE_ABS_DB, mean_db - SILENCE_REL_DB)
    silences = detect_silences(env_db, ENVELOPE_RATE, silence_thr, SILENCE_MIN_S, duration)
    if token:
        token.raise_if_cancelled()
    peaks = detect_peaks(env_db, ENVELOPE_RATE, floor_db=silence_thr)

    log.info(
        "audio signals computed",
        extra=ctx(
            wav=str(wav),
            duration=round(duration, 2),
            mean_db=round(mean_db, 2),
            peak_db=round(peak_db, 2),
            silences=len(silences),
            peaks=len(peaks),
            seconds=round(time.monotonic() - t0, 2),
        ),
    )
    return AudioSignals(
        sample_rate=ENVELOPE_RATE,
        rms_db=[round(float(v), 2) for v in env_db],
        mean_db=round(mean_db, 2),
        peak_db=round(peak_db, 2),
        silences=silences,
        peaks=peaks,
    )


def detect_silences(
    env_db: NDArray[np.float64],
    rate: float,
    threshold_db: float,
    min_duration_s: float,
    duration: float,
) -> list[SilenceInterval]:
    """Runs of envelope samples strictly below ``threshold_db`` lasting at least ``min_duration_s``."""
    if env_db.size == 0:
        return []
    below = env_db < threshold_db
    # boundaries of True runs
    padded = np.concatenate([[False], below, [False]])
    diff = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1)  # exclusive
    min_len = min_duration_s - 1e-9
    out: list[SilenceInterval] = []
    for s, e in zip(starts, ends, strict=True):
        t0 = s / rate
        t1 = min(e / rate, duration)
        if t1 - t0 >= min_len:
            out.append(SilenceInterval(start=round(t0, 3), end=round(t1, 3)))
    return out


def _moving_average(x: NDArray[np.float64], width: int) -> NDArray[np.float64]:
    if width <= 1 or x.size == 0:
        return x.copy()
    pad_l = width // 2
    pad_r = width - 1 - pad_l
    padded = np.pad(x, (pad_l, pad_r), mode="edge")
    csum = np.cumsum(np.concatenate([[0.0], padded]))
    return (csum[width:] - csum[:-width]) / width


def _rolling_median(x: NDArray[np.float64], width: int, stride: int) -> NDArray[np.float64]:
    """Centered rolling median evaluated every ``stride`` samples and linearly interpolated (bounded memory)."""
    n = x.size
    if n == 0:
        return x.copy()
    width = max(1, min(width, n))
    half = width // 2
    padded = np.pad(x, (half, width - 1 - half), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, width)  # (n, width) view, no copy
    idx = np.arange(0, n, max(1, stride))
    if idx[-1] != n - 1:
        idx = np.append(idx, n - 1)
    med = np.empty(idx.size, dtype=np.float64)
    block = 512  # rows per median call → at most 512*width floats materialized
    for b in range(0, idx.size, block):
        sel = idx[b : b + block]
        med[b : b + block] = np.median(windows[sel], axis=1)
    return np.interp(np.arange(n), idx, med)


def detect_peaks(
    env_db: NDArray[np.float64],
    rate: float,
    *,
    floor_db: float = SILENCE_ABS_DB,
    min_rise_db: float = PEAK_MIN_RISE_DB,
    median_window_s: float = PEAK_MEDIAN_WINDOW_S,
    min_distance_s: float = PEAK_MIN_DISTANCE_S,
    smooth_s: float = PEAK_SMOOTH_S,
) -> list[float]:
    """Times (s) of salient loudness peaks, sorted by time."""
    n = env_db.size
    if n < 3:
        return []
    smooth = _moving_average(env_db, max(1, round(smooth_s * rate)))
    median = _rolling_median(smooth, max(1, round(median_window_s * rate)), stride=max(1, round(rate)))
    rise = smooth - median
    # local maxima (plateaus: first sample of the plateau)
    left = np.concatenate([[-np.inf], smooth[:-1]])
    right = np.concatenate([smooth[1:], [-np.inf]])
    is_max = (smooth > left) & (smooth >= right)
    cand = np.flatnonzero(is_max & (rise >= min_rise_db) & (smooth > floor_db))
    if cand.size == 0:
        return []
    order = cand[np.argsort(-rise[cand], kind="stable")]
    min_dist = min_distance_s * rate
    accepted: list[int] = []
    for i in order:
        if all(abs(int(i) - j) >= min_dist for j in accepted):
            accepted.append(int(i))
    # Report the time of the loudest raw envelope window within the smoothing span around each peak
    half = max(1, round(smooth_s * rate)) // 2
    times: list[float] = []
    for i in sorted(accepted):
        lo, hi = max(0, i - half), min(n, i + half + 1)
        j = lo + int(np.argmax(env_db[lo:hi]))
        times.append(round((j + 0.5) / rate, 2))
    return times


# --------------------------------------------------------------------------- waveform
def compute_waveform(wav: Path, peaks_per_second: int = 50, token: CancelToken | None = None) -> Waveform:
    """Max-abs amplitude per bucket normalized to full scale (0-1), ``peaks_per_second`` buckets per second."""
    if peaks_per_second <= 0:
        raise AppError(ErrorCode.VALIDATION, "peaks_per_second must be positive")
    info = wav_info(wav)
    sr = info.sample_rate
    if sr <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "WAV has an invalid sample rate", details={"path": str(wav)})
    bucket = max(1, round(sr / peaks_per_second))
    chunk_frames = max(bucket, int(_CHUNK_SECONDS * sr) // bucket * bucket)

    parts: list[NDArray[np.float64]] = []
    carry = np.empty(0, dtype=np.float64)
    total = 0
    for _, data in _iter_wav_chunks(wav, chunk_frames, token):
        total += data.size
        if carry.size:
            data = np.concatenate([carry, data])
        n_full = data.size // bucket
        if n_full:
            parts.append(np.abs(data[: n_full * bucket].reshape(n_full, bucket)).max(axis=1))
        carry = data[n_full * bucket :]
    if carry.size:
        parts.append(np.array([np.abs(carry).max()]))
    peaks = np.concatenate(parts) / FULL_SCALE if parts else np.empty(0)
    peaks = np.clip(peaks, 0.0, 1.0)
    duration = total / sr
    return Waveform(
        peaks_per_second=peaks_per_second,
        peaks=[round(float(v), 4) for v in peaks],
        duration=round(duration, 3),
    )


def silence_coverage(start: float, end: float, silences: list[SilenceInterval]) -> float:
    """Fraction (0-1) of ``[start, end]`` covered by silence intervals (assumed sorted, non-overlapping)."""
    span = end - start
    if span <= 0:
        return 0.0
    covered = 0.0
    for s in silences:
        if s.end <= start:
            continue
        if s.start >= end:
            break
        covered += min(end, s.end) - max(start, s.start)
    return max(0.0, min(1.0, covered / span))


__all__ = [
    "compute_audio_signals",
    "compute_waveform",
    "detect_peaks",
    "detect_silences",
    "extract_audio",
    "has_audio_stream",
    "silence_coverage",
    "wav_info",
]

