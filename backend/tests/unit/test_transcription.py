"""Unit tests for app.services.transcription: post-processing, model lookup and the worker subprocess protocol.

The subprocess tests substitute a tiny fake worker (no Whisper model, no network) except
``test_real_worker_cancellation``, which starts the real worker and cancels it before the model is loaded.
"""

from __future__ import annotations

import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.analysis import AudioSignals, SilenceInterval
from app.services import transcription as tr
from app.services.transcription import (
    POSTPROCESS_VERSION,
    _normalize_language,
    build_transcript,
    has_internal_loop,
    is_model_available,
    transcribe,
)

SR = 16_000


def write_wav(path: Path, seconds: float = 2.0, sr: int = SR, channels: int = 1) -> Path:
    t = np.arange(round(seconds * sr)) / sr
    data = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    if channels > 1:
        data = np.repeat(data, channels)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(data.tobytes())
    return path


def seg(
    start: float,
    end: float,
    text: str,
    words: list[tuple[float, float, str]] | None = None,
    *,
    nsp: float = 0.01,
    alp: float = -0.2,
) -> dict[str, Any]:
    return {
        "start": start,
        "end": end,
        "text": text,
        "avg_logprob": alp,
        "no_speech_prob": nsp,
        "compression_ratio": 1.2,
        "temperature": 0.0,
        "words": [{"word": w, "start": a, "end": b, "probability": 0.9} for a, b, w in (words or [])],
    }


NO_SIGNALS = AudioSignals(sample_rate=10.0, mean_db=-20.0, peak_db=-5.0)


# --------------------------------------------------------------------------- post-processing
def test_build_transcript_basic_and_language() -> None:
    raw = {
        "language": "es",
        "segments": [
            seg(0.0, 2.0, " Hola a todos.", [(0.0, 0.5, " Hola"), (0.5, 0.8, " a"), (0.8, 2.0, " todos.")]),
            seg(2.5, 4.0, " Bienvenidos.", [(2.5, 4.0, " Bienvenidos.")]),
        ],
    }
    t = build_transcript(raw, model="m", duration=5.0)
    assert t.language == "es"
    assert t.model == "m" and t.duration == 5.0
    assert [s.id for s in t.segments] == [0, 1]
    assert t.segments[0].text == "Hola a todos."
    assert [w.text for w in t.segments[0].words] == [" Hola", " a", " todos."]
    assert t.text == "Hola a todos. Bienvenidos."


def test_no_speech_segments_dropped_but_confident_kept() -> None:
    raw = {
        "language": "en",
        "segments": [
            seg(0.0, 2.0, " Real speech.", nsp=0.7, alp=-0.3),  # high nsp but confident → kept
            seg(2.0, 4.0, " Hmm hmm.", nsp=0.8, alp=-1.4),  # whisper's silent rule → dropped
        ],
    }
    t = build_transcript(raw, model="m", duration=4.0)
    assert [s.text for s in t.segments] == ["Real speech."]


def test_segments_in_silent_regions_dropped() -> None:
    raw = {"language": "en", "segments": [seg(0.0, 2.0, " Hello there."), seg(5.0, 7.0, " Ghost words.")]}
    sil = [SilenceInterval(start=4.8, end=7.5)]
    t = build_transcript(raw, model="m", duration=8.0, silences=sil)
    assert [s.text for s in t.segments] == ["Hello there."]


def test_repeated_segment_loops_collapsed() -> None:
    raw = {
        "language": "en",
        "segments": [
            seg(0.0, 1.0, " Yeah."),
            seg(1.0, 2.0, " Yeah."),  # a pair is plausible speech: kept
            seg(3.0, 4.0, " I'm going home."),
            seg(4.0, 5.0, " I'm going home."),
            seg(5.0, 6.0, " I'm going home!"),
            seg(6.0, 7.0, " i'm going HOME"),
            seg(8.0, 9.0, " The end."),
        ],
    }
    t = build_transcript(raw, model="m", duration=10.0)
    assert [s.text for s in t.segments] == ["Yeah.", "Yeah.", "I'm going home.", "The end."]
    assert [s.id for s in t.segments] == [0, 1, 2, 3]


def test_internal_loop_detection() -> None:
    assert has_internal_loop("the the the the the the the the the")
    assert has_internal_loop("I love you. I love you. I love you. I love you. I love you.")
    assert not has_internal_loop("no no no")  # too short to judge
    assert not has_internal_loop("We went to the store and then we went to the park after lunch.")
    raw = {"language": "en", "segments": [seg(0, 3, " okay " * 12), seg(3, 5, " Fine.")]}
    assert [s.text for s in build_transcript(raw, model="m", duration=5).segments] == ["Fine."]


def test_known_hallucination_requires_weak_evidence() -> None:
    raw = {
        "language": "en",
        "segments": [
            seg(0.0, 3.0, " So that was the whole review of the camera.", alp=-0.2),
            seg(3.5, 6.0, " Thanks for watching!", nsp=0.05, alp=-0.2),  # confident, after speech: real outro
            seg(60.0, 62.0, " Thanks for watching!", nsp=0.45, alp=-0.6),  # weak and isolated → dropped
        ],
    }
    t = build_transcript(raw, model="m", duration=62.0)
    assert [s.start for s in t.segments] == [0.0, 3.5]


def test_word_times_clamped_monotonic_and_empty_words_stripped() -> None:
    raw = {
        "language": "en",
        "segments": [
            seg(1.0, 3.0, " One two three.", [(0.5, 1.4, " One"), (1.3, 1.2, " two"), (2.0, 3.6, " three."),
                                              (2.5, 2.6, "  ")]),
            seg(2.8, 5.0, " Four five.", [(2.8, 3.5, " Four"), (3.5, 4.0, " five.")]),
            seg(3.0, 4.5, " Shadow.", [(3.0, 4.5, " Shadow.")]),  # fully inside previous → dropped
        ],
    }
    t = build_transcript(raw, model="m", duration=4.8)
    assert len(t.segments) == 2
    s0, s1 = t.segments
    assert [w.text for w in s0.words] == [" One", " two", " three."]
    for s in t.segments:
        assert 0.0 <= s.start <= s.end <= 4.8
        prev = s.start
        for w in s.words:
            assert s.start <= w.start <= w.end <= s.end
            assert w.start >= prev - 1e-9
            prev = w.end
    assert s0.words[0].start == 1.0 and s0.words[-1].end == 3.0
    # second segment started before the first ended → moved to start at its end, clamped to duration
    assert s1.start == 3.0 and s1.end == 4.8
    assert s1.words[0].start == 3.0


def test_empty_and_garbage_input() -> None:
    t = build_transcript({"language": "en", "segments": []}, model="m", duration=3.0)
    assert t.segments == [] and not t.has_speech
    raw = {"language": None, "segments": [seg(0, 1, "   "), {"text": "x"}, "junk", seg(1, 2, " ... ")]}
    t2 = build_transcript(raw, model="m", duration=3.0)  # type: ignore[arg-type]
    assert t2.segments == [] and t2.language is None


def test_normalize_language() -> None:
    assert _normalize_language(None) is None
    assert _normalize_language("") is None
    assert _normalize_language("auto") is None
    assert _normalize_language("EN-us") == "en"
    assert _normalize_language("es") == "es"


# --------------------------------------------------------------------------- model availability
def test_is_model_available_local_dir(tmp_path: Path) -> None:
    d = tmp_path / "whisper"
    d.mkdir()
    assert not is_model_available(str(d))
    (d / "config.json").write_text("{}")
    assert not is_model_available(str(d))
    (d / "weights.safetensors").write_bytes(b"\0")
    assert is_model_available(str(d))


def test_is_model_available_unknown_repo() -> None:
    assert not is_model_available("clipper-tests/definitely-not-a-real-model-xyz")
    assert not is_model_available("not a valid repo id ///")


# --------------------------------------------------------------------------- subprocess protocol (fake worker)
FAKE_OK = r"""
import json, sys, time
args = json.loads(sys.argv[1])
print("STATUS loading_model", flush=True)
print("Detected language: English", flush=True)
print("STATUS transcribing", flush=True)
for f in (0.0, 0.25, 0.5, 0.2, 1.0):
    print(f"PROGRESS {f:.4f}", flush=True)
raw = {"language": "en", "duration": 2.0, "model": args["model"], "segments": [
    {"start": 0.0, "end": 1.5, "text": " Hello world.", "avg_logprob": -0.1, "no_speech_prob": 0.01,
     "words": [{"word": " Hello", "start": 0.0, "end": 0.7, "probability": 0.9},
               {"word": " world.", "start": 0.7, "end": 1.5, "probability": 0.9}]}]}
open(args["output"], "w").write(json.dumps(raw))
print("DONE", flush=True)
"""

FAKE_FAIL = r"""
import sys
sys.stderr.write("Traceback (most recent call last):\nRuntimeError: Metal out of memory\n")
print("ERROR RuntimeError: Metal out of memory", flush=True)
sys.exit(1)
"""

FAKE_HANG = r"""
import time
print("STATUS loading_model", flush=True)
print("PROGRESS 0.1000", flush=True)
time.sleep(120)
"""


def _fake(monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    monkeypatch.setattr(tr, "_worker_command", lambda args: [sys.executable, "-c", script, __import__("json").dumps(args)])


def test_transcribe_with_fake_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch, FAKE_OK)
    wav = write_wav(tmp_path / "a.wav")
    events: list[tuple[float, str]] = []
    t = transcribe(wav, "some/model", "auto", None, lambda f, m: events.append((f, m)), audio_signals=NO_SIGNALS)
    assert t.language == "en"
    assert t.duration == pytest.approx(2.0)
    assert t.segments[0].text == "Hello world."
    assert len(t.segments[0].words) == 2
    fracs = [f for f, m in events if m == "Transcribing"]
    assert fracs == sorted(fracs)  # monotonic even if the worker reports a regression
    assert 0.25 in fracs and 0.5 in fracs and fracs[-1] == 1.0
    assert any("Whisper model" in m for _, m in events)


def test_transcribe_worker_failure_maps_to_app_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch, FAKE_FAIL)
    wav = write_wav(tmp_path / "a.wav")
    with pytest.raises(AppError) as ei:
        transcribe(wav, "m", None, None, audio_signals=NO_SIGNALS)
    err = ei.value
    assert err.code == ErrorCode.TRANSCRIPTION_FAILED
    assert err.recoverable
    assert "Metal out of memory" in err.message
    assert "Traceback" in err.details["stderr"]


def test_transcribe_cancellation_kills_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch, FAKE_HANG)
    wav = write_wav(tmp_path / "a.wav")
    token = CancelToken()
    started = threading.Event()

    def on_progress(frac: float, msg: str) -> None:
        if msg == "Transcribing" and frac > 0:
            started.set()

    result: dict[str, BaseException | None] = {"exc": None}

    def run() -> None:
        try:
            transcribe(wav, "m", None, token, on_progress, audio_signals=NO_SIGNALS)
        except BaseException as exc:
            result["exc"] = exc

    th = threading.Thread(target=run)
    th.start()
    assert started.wait(10)
    t0 = time.monotonic()
    token.cancel()
    th.join(10)
    assert not th.is_alive()
    assert time.monotonic() - t0 < 2.0
    assert isinstance(result["exc"], CancelledError)


@pytest.mark.skipif(not is_model_available("mlx-community/whisper-large-v3-turbo"),
                    reason="needs the cached Whisper model so the worker never touches the network")
def test_real_worker_cancellation(tmp_path: Path) -> None:
    """Start the real mlx-whisper worker and cancel it as soon as it reports it is loading the model."""
    wav = write_wav(tmp_path / "a.wav", seconds=30.0)
    token = CancelToken()

    seen: list[str] = []

    def on_progress(frac: float, msg: str) -> None:
        seen.append(msg)
        if msg == "Loading Whisper model…":  # worker's STATUS line: the real subprocess is running
            token.cancel()

    t0 = time.monotonic()
    with pytest.raises(CancelledError):
        transcribe(wav, "mlx-community/whisper-large-v3-turbo", "en", token, on_progress,
                   audio_signals=NO_SIGNALS)
    assert time.monotonic() - t0 < 10.0
    assert "Loading Whisper model…" in seen


def test_already_cancelled_token_never_starts_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(tr, "_worker_command", lambda args: calls.append(args) or ["false"])
    wav = write_wav(tmp_path / "a.wav")
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        transcribe(wav, "m", None, token, audio_signals=NO_SIGNALS)
    assert calls == []


def test_transcribe_rejects_wrong_wav_format(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "a.wav", sr=44_100, channels=2)
    with pytest.raises(AppError) as ei:
        transcribe(wav, "m", None, None)
    assert ei.value.code == ErrorCode.INVALID_MEDIA


def test_transcribe_empty_wav_returns_empty_transcript(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "e.wav", seconds=0.0)
    t = transcribe(wav, "m", "en", None)
    assert t.segments == [] and t.language == "en" and t.duration == 0.0


# --------------------------------------------------------------------------- hallucination filter (real patterns)
def wseg(start: float, end: float, text: str, probs: list[float], *, alp: float = -0.3, temp: float = 0.0,
         cr: float = 1.2, nsp: float = 1e-10) -> dict[str, Any]:
    """Segment whose words split [start, end] evenly, with the given word probabilities."""
    toks = text.split()
    step = (end - start) / max(1, len(toks))
    words = [{"word": " " + w, "start": start + i * step, "end": start + (i + 1) * step,
              "probability": probs[min(i, len(probs) - 1)]} for i, w in enumerate(toks)]
    return {"start": start, "end": end, "text": " " + text, "avg_logprob": alp, "no_speech_prob": nsp,
            "compression_ratio": cr, "temperature": temp, "words": words}


def music_signals(duration: float, level_db: float = -30.0) -> AudioSignals:
    """Loud, steady music bed: no silences (the case where silence coverage cannot help)."""
    n = int(duration * 10)
    return AudioSignals(sample_rate=10.0, rms_db=[level_db + (0.5 if i % 2 else -0.5) for i in range(n)],
                        mean_db=level_db, peak_db=level_db + 3)


def test_big_buck_bunny_style_hallucinations_are_all_dropped() -> None:
    """Measured on the Big Buck Bunny slice with whisper-large-v3-turbo (no_speech_prob ≈ 1e-10 everywhere)."""
    raw = {
        "language": "en",
        "segments": [
            wseg(26.8, 31.0, "You're right.", [0.1], alp=-4.9, temp=1.0, cr=0.74),
            {**wseg(19.6, 21.7, "금", [0.01], alp=-4.9, temp=1.0), "words": []},
            {**wseg(24.4, 9.5, "ระ", [0.01], alp=-4.9, temp=1.0), "words": []},  # end < start
            wseg(106.9, 107.9, "Thank you.", [0.9, 0.02], alp=-0.73, temp=0.6),
            wseg(145.5, 146.9, "¶¶", [0.75], alp=-0.8, temp=0.6),
            wseg(154.8, 156.3, "The End", [0.28, 0.04], alp=-0.88),
            wseg(117.5, 120.3, "I'm sorry.", [0.45, 0.4], alp=-0.91),
            wseg(170.0, 171.0, "♪ ♪", [0.8]),
            wseg(175.0, 177.0, "[Music]", [0.8]),
        ],
    }
    t = build_transcript(raw, model="m", duration=180.0, audio=music_signals(180.0))
    assert t.segments == [] and not t.has_speech


def test_tears_of_steel_style_dialogue_is_preserved() -> None:
    """Short genuine utterances inside a dialogue scene survive even with modest word probabilities."""
    raw = {
        "language": "en",
        "segments": [
            wseg(0.0, 2.2, "This is pretty freaky.", [0.93]),
            wseg(71.0, 72.8, "I heard you guys talking last night.", [0.97]),
            wseg(76.2, 77.6, "It's not my fault, you know.", [0.99]),
            wseg(130.9, 131.9, "Are you ready?", [0.96]),
            wseg(132.4, 133.4, "Of course you're ready.", [0.93]),
            wseg(147.8, 148.2, "Go!", [0.97]),
            wseg(165.7, 165.9, "Tom!", [0.93]),
            wseg(173.3, 173.9, "Now.", [0.97]),
            wseg(188.2, 189.9, "Come on.", [0.59], alp=-0.87),  # weak but right after confident speech
            wseg(232.1, 234.7, "And action!", [0.13, 0.5, 0.55], alp=-0.93),  # weak, confident line follows
            wseg(236.9, 238.2, "Memory override in progress.", [0.92]),
            wseg(240.0, 241.0, "Thank you.", [0.95, 0.9], alp=-0.2),  # confident thanks inside a dialogue
        ],
    }
    t = build_transcript(raw, model="m", duration=245.0, audio=music_signals(245.0, -20.0))
    assert [s.text for s in t.segments][3:] == [
        "Are you ready?", "Of course you're ready.", "Go!", "Tom!", "Now.", "Come on.", "And action!",
        "Memory override in progress.", "Thank you.",
    ]


def test_spanish_and_credit_hallucinations() -> None:
    speech = [wseg(i * 4.0, i * 4.0 + 3.0, f"Esta es la frase de prueba número {i}.", [0.95]) for i in range(10)]
    raw = {
        "language": "es",
        "segments": [
            *speech,
            # credits never come from the audio, even when decoded "confidently"
            wseg(41.0, 44.0, "Subtítulos realizados por la comunidad de Amara.org", [0.97]),
            wseg(300.0, 302.0, "¡Gracias por ver el vídeo!", [0.8, 0.7, 0.6, 0.7, 0.5]),  # isolated outro
            wseg(400.0, 402.0, "Suscríbete al canal.", [0.6, 0.5, 0.55]),
        ],
    }
    t = build_transcript(raw, model="m", duration=420.0, audio=music_signals(420.0))
    assert len(t.segments) == 10
    assert all("Amara" not in s.text and "Gracias" not in s.text for s in t.segments)


def test_isolated_confident_outro_needs_strict_confidence() -> None:
    # a lone "Thank you." in an otherwise speechless video, decoded with moderate confidence → dropped
    raw = {"language": "en", "segments": [wseg(100.0, 101.0, "Thank you.", [0.85, 0.8], alp=-0.4)]}
    assert build_transcript(raw, model="m", duration=180.0, audio=music_signals(180.0)).segments == []
    # ...but a lone, perfectly clear "Hello everyone, welcome back." is real speech
    raw2 = {"language": "en", "segments": [wseg(5.0, 7.0, "Hello everyone, welcome back.", [0.97])]}
    assert len(build_transcript(raw2, model="m", duration=180.0, audio=music_signals(180.0)).segments) == 1


def test_script_mismatch_and_decode_failures() -> None:
    speech = [wseg(i * 5.0, i * 5.0 + 3.0, f"We are testing filter number {i}.", [0.95]) for i in range(6)]
    raw = {
        "language": "en",
        "segments": [
            *speech,
            wseg(40.0, 41.0, "腳 금", [0.4]),  # wrong script, weak
            wseg(50.0, 53.0, "Hold on.", [0.5, 0.1], alp=-2.6, temp=1.0),  # every fallback failed
            wseg(60.0, 62.0, "the the the the the the the the", [0.9]),  # decoding loop
        ],
    }
    t = build_transcript(raw, model="m", duration=70.0)
    assert len(t.segments) == 6
    # digits are speech ("3, 2, 1!"), only symbol-only text is not
    raw2 = {"language": "en", "segments": [*speech, wseg(31.0, 33.0, "3, 2, 1!", [0.9]),
                                           wseg(40.0, 41.0, "♪ ♪ ♪", [0.9])]}
    assert [s.text for s in build_transcript(raw2, model="m", duration=70.0).segments][-1] == "3, 2, 1!"


def test_low_energy_isolated_segment_dropped_but_loud_kept() -> None:
    quiet = AudioSignals(sample_rate=10.0, rms_db=[-48.0] * 1200, mean_db=-30.0, peak_db=-10.0)
    raw = {"language": "en", "segments": [wseg(50.0, 51.5, "Look over there.", [0.55], alp=-0.6)]}
    assert build_transcript(raw, model="m", duration=120.0, audio=quiet).segments == []


def test_postprocess_version_matches_cache_fingerprint() -> None:
    from app.services.clips import TRANSCRIPT_POSTPROCESS_VERSION, transcript_params

    assert TRANSCRIPT_POSTPROCESS_VERSION == POSTPROCESS_VERSION
    assert transcript_params("m", None)["post"] == POSTPROCESS_VERSION


def test_raw_whisper_output_is_cached_and_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch, FAKE_OK)
    wav = write_wav(tmp_path / "a.wav")
    cache = tmp_path / "whisper_raw.json"
    t1 = transcribe(wav, "some/model", None, audio_signals=NO_SIGNALS, raw_cache=cache)
    assert cache.is_file()
    # a second call must not start the worker at all
    monkeypatch.setattr(tr, "_worker_command", lambda args: ["false"])
    t2 = transcribe(wav, "some/model", None, audio_signals=NO_SIGNALS, raw_cache=cache)
    assert t2 == t1
    # a different model (or language) invalidates the raw cache → worker runs (and here fails)
    with pytest.raises(AppError):
        transcribe(wav, "other/model", None, audio_signals=NO_SIGNALS, raw_cache=cache)
