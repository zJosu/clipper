"""Active speaker detection for Smart Crop: who is talking, and where their face is.

Voices and faces are analysed separately and then matched:

1. **Voices** — speaker diarization of the clip range (plus a little context) with sherpa-onnx: pyannote
   segmentation 3.0 (MIT) + WeSpeaker ResNet34 embeddings (Apache 2.0). It says *when* the speaker changes and
   groups the turns by voice.
2. **Faces** — the source range decoded at 960 px / 12.5 fps (a 320 px proxy is far too small for lips): YuNet
   faces with landmarks, short tracks, SFace embeddings (Apache 2.0) to join the tracks of the same person across
   camera moves and cuts, and a lip-motion score per face (landmark-aligned mouth patch vs. the previous frame,
   minus the eye band so head and camera motion cancel out).
3. **Matching** — for each voice, the person whose lips move *more than the other people's in the same frames*
   while that voice talks, averaged over all its turns (one noisy turn does not decide). Only clear matches are
   kept; the rest stay unknown and the camera simply holds.

The result (:class:`SpeakerTrack`) is cached per source range; :func:`reframing.plan_reframe` turns it into shots.
Everything runs locally; the models are fetched by ``scripts/fetch_assets.sh``.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import wave
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from app.config import BACKEND_DIR, get_settings
from app.core.cache import ArtifactCache
from app.core.errors import CancelledError
from app.core.proc import CancelToken
from app.logging_setup import ctx
from app.schemas.analysis import PersonBox, SpeakerTrack, SpeakerTurn

log = logging.getLogger(__name__)

SPEAKER_TRACK_VERSION = 1
MODELS_DIR = BACKEND_DIR / "assets" / "models"
SEGMENTATION_MODEL = MODELS_DIR / "speaker-segmentation-pyannote-3.0.onnx"
EMBEDDING_MODEL = MODELS_DIR / "speaker-embedding-wespeaker-resnet34.onnx"
FACE_DETECTOR_MODEL = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
FACE_RECOGNIZER_MODEL = MODELS_DIR / "face_recognition_sface_2021dec.onnx"

TRACK_FPS = 12.5
TRACK_WIDTH = 960
FACE_SCORE = 0.6
MIN_FACE_EYE_PX = 8.0  # inter-ocular distance below this: too small for lips
MIN_EMBED_FACE_PX = 36.0
MAX_EMBEDS_PER_TRACK = 40
TRACK_GAP_FRAMES = 12  # a face may disappear this long (~1 s) and keep its track
IDENTITY_COSINE = 0.42  # SFace: same person above this cosine similarity
PROMINENT_REL_H = 0.45  # people in the background (smaller faces) are ignored
DIARIZATION_CONTEXT_S = 4.0
CLUSTER_THRESHOLD = 0.8
MIN_EVIDENCE = 0.06  # lip motion above the others while the voice talks (normalized units)
MIN_MARGIN = 0.04  # ...and clearly above the second candidate
MIN_EVIDENCE_FRAMES = 6

FloatArray = NDArray[Any]


# =========================================================================== availability
def models_present() -> bool:
    return all(p.is_file() for p in (SEGMENTATION_MODEL, EMBEDDING_MODEL, FACE_DETECTOR_MODEL, FACE_RECOGNIZER_MODEL))


@lru_cache(maxsize=1)
def _sherpa() -> Any | None:
    try:
        import sherpa_onnx
    except ImportError:
        return None
    return sherpa_onnx


def available() -> bool:
    return models_present() and _sherpa() is not None


def cache_params(start: float, end: float) -> dict[str, Any]:
    return {"v": SPEAKER_TRACK_VERSION, "start": round(start, 2), "end": round(end, 2), "fps": TRACK_FPS,
            "w": TRACK_WIDTH, "cluster": CLUSTER_THRESHOLD}


# =========================================================================== entry point
def speaker_track(media_path: Path, wav_path: Path, start: float, end: float, *, cache: ArtifactCache | None = None,
                  token: CancelToken | None = None) -> SpeakerTrack | None:
    """Speaker analysis of ``[start, end]`` of the source (cached). ``None`` when the models are missing or the
    audio / video cannot be read: Smart Crop then works as before."""
    if end - start < 1.0 or not available() or not Path(wav_path).is_file() or not Path(media_path).is_file():
        return None
    params = cache_params(start, end)
    if cache is not None:
        cached = cache.load("speakers", SpeakerTrack, params)
        if cached is not None:
            return cached
    try:
        voices = diarize(Path(wav_path), start, end)
        people = track_people(Path(media_path), start, end, token)
    except CancelledError:
        raise
    except Exception as exc:  # optional analysis: never fails a pipeline or a re-plan
        log.warning("speaker analysis failed", extra=ctx(error=str(exc), start=start, end=end))
        return None
    mapping = assign_voices(voices, people.activity, start, TRACK_FPS)
    track = SpeakerTrack(
        start=start, end=end, fps=TRACK_FPS,
        frames=[[PersonBox(person=p, x=b[0], y=b[1], w=b[2], h=b[3]) for p, b in fr.items()] for fr in people.boxes],
        turns=[SpeakerTurn(start=a, end=b, voice=v, person=mapping.get(v)) for a, b, v in voices],
    )
    log.info("speaker analysis", extra=ctx(start=start, end=end, voices=len({v for _, _, v in voices}),
                                          people=people.count, mapped=len(mapping)))
    if cache is not None:
        cache.save("speakers", track, params)
    return track


# =========================================================================== voices
_diarizer_lock = threading.Lock()


@lru_cache(maxsize=1)
def _diarizer() -> Any:
    so = _sherpa()
    assert so is not None
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEGMENTATION_MODEL)), num_threads=4),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=str(EMBEDDING_MODEL), num_threads=4),
        clustering=so.FastClusteringConfig(num_clusters=-1, threshold=CLUSTER_THRESHOLD),
        min_duration_on=0.2,
        min_duration_off=0.3,
    )
    if not cfg.validate():
        raise RuntimeError("invalid speaker diarization config")
    return so.OfflineSpeakerDiarization(cfg)


def read_wav_range(wav_path: Path, start: float, end: float) -> tuple[FloatArray, int, float]:
    """Mono float32 samples of ``[start, end]`` (clamped to the file), the sample rate and the actual start."""
    with wave.open(str(wav_path)) as w:
        sr = w.getframerate()
        total = w.getnframes() / sr
        a, b = max(0.0, start), min(total, end)
        w.setpos(int(a * sr))
        raw = w.readframes(max(0, int((b - a) * sr)))
        channels, width = w.getnchannels(), w.getsampwidth()
    if width != 2:
        raise ValueError(f"unsupported wav sample width {width}")
    pcm = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    return pcm, sr, a


def diarize(wav_path: Path, start: float, end: float) -> list[tuple[float, float, int]]:
    """(start, end, voice) turns inside ``[start, end]`` (source time), from a diarization with some context."""
    pcm, sr, a = read_wav_range(wav_path, start - DIARIZATION_CONTEXT_S, end + DIARIZATION_CONTEXT_S)
    if len(pcm) < sr:
        return []
    with _diarizer_lock:
        sd = _diarizer()
        if sd.sample_rate != sr:
            raise ValueError(f"diarization expects {sd.sample_rate} Hz audio, got {sr}")
        result = sd.process(pcm).sort_by_start_time()
    turns: list[tuple[float, float, int]] = []
    for r in result:
        t0, t1 = max(start, a + r.start), min(end, a + r.end)
        if t1 - t0 >= 0.05:
            turns.append((round(t0, 3), round(t1, 3), int(r.speaker)))
    return turns


# =========================================================================== faces
@dataclass
class _Track:
    cx: float
    cy: float
    fw: float
    last: int
    mouth: FloatArray | None = None
    eyes: FloatArray | None = None
    feats: list[FloatArray] = field(default_factory=list)


@dataclass
class People:
    """Per frame: person → normalized face box, and person → lip activity (when measurable)."""

    boxes: list[dict[int, tuple[float, float, float, float]]]
    activity: list[dict[int, float]]
    count: int


def _patch(gray: FloatArray, cx: float, cy: float, w: float, h: float, size: tuple[int, int]) -> FloatArray | None:
    x0, y0 = round(cx - w / 2), round(cy - h / 2)
    x1, y1 = round(cx + w / 2), round(cy + h / 2)
    if x0 < 0 or y0 < 0 or x1 > gray.shape[1] or y1 > gray.shape[0] or x1 - x0 < 4 or y1 - y0 < 4:
        return None
    p = cv2.resize(gray[y0:y1, x0:x1], size, interpolation=cv2.INTER_AREA).astype(np.float32)
    return (p - p.mean()) / (p.std() + 8.0)  # contrast-normalized: lighting changes do not count as motion


def cluster_identities(track_feats: dict[int, list[FloatArray]], threshold: float = IDENTITY_COSINE) -> dict[int, int]:
    """Track id → person id: tracks whose mean face embedding is close enough belong to the same person (greedy,
    longest tracks first)."""
    people: list[FloatArray] = []  # running (unnormalized) sums
    out: dict[int, int] = {}
    for tid, feats in sorted(track_feats.items(), key=lambda kv: -len(kv[1])):
        if not feats:
            continue
        e = np.mean(feats, axis=0)
        e = e / (np.linalg.norm(e) + 1e-9)
        best, best_sim = -1, -1.0
        for j, s in enumerate(people):
            sim = float(e @ (s / (np.linalg.norm(s) + 1e-9)))
            if sim > best_sim:
                best, best_sim = j, sim
        if best >= 0 and best_sim >= threshold:
            people[best] = people[best] + e * len(feats)
            out[tid] = best
        else:
            people.append(e * len(feats))
            out[tid] = len(people) - 1
    return out


def track_people(media_path: Path, start: float, end: float, token: CancelToken | None = None) -> People:
    """Faces of ``[start, end]`` grouped by person, with a lip-motion score per frame (see module doc)."""
    settings = get_settings()
    src_w, src_h = _probe_size(media_path)
    w = TRACK_WIDTH if src_w >= TRACK_WIDTH else src_w - src_w % 2
    h = max(2, round(src_h * w / src_w / 2) * 2)
    cmd = [settings.ffmpeg_bin, "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(media_path), "-an", "-vf", f"scale={w}:{h},fps={TRACK_FPS}", "-pix_fmt", "bgr24",
           "-f", "rawvideo", "-"]
    det = cv2.FaceDetectorYN.create(str(FACE_DETECTOR_MODEL), "", (w, h), FACE_SCORE, 0.3, 50)
    rec = cv2.FaceRecognizerSF.create(str(FACE_RECOGNIZER_MODEL), "")
    tracks: dict[int, _Track] = {}
    raw_frames: list[list[tuple[int, tuple[float, float, float, float], float | None]]] = []
    next_id = 0
    frame_bytes = w * h * 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    if token is not None:
        token.register(proc.pid)
    try:
        assert proc.stdout is not None
        i = 0
        while True:
            if token is not None:
                token.raise_if_cancelled()
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            img = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            _, faces = det.detect(img)
            current: list[tuple[int, tuple[float, float, float, float], float | None]] = []
            used: set[int] = set()
            for f in faces if faces is not None else []:
                x, y, fw, fh = (float(v) for v in f[:4])
                reye, leye = np.array(f[4:6]), np.array(f[6:8])
                mright, mleft = np.array(f[10:12]), np.array(f[12:14])
                eye_d = float(np.linalg.norm(leye - reye))
                if eye_d < MIN_FACE_EYE_PX:
                    continue
                mc, ec = (mright + mleft) / 2, (reye + leye) / 2
                mouth = _patch(gray, mc[0], mc[1] + 0.12 * eye_d, 1.1 * eye_d, 0.75 * eye_d, (32, 22))
                eyes = _patch(gray, ec[0], ec[1], 1.7 * eye_d, 0.55 * eye_d, (48, 16))
                cx, cy = x + fw / 2, y + fh / 2
                best, best_d = -1, float("inf")
                for tid, tr in tracks.items():
                    if tid in used or i - tr.last > TRACK_GAP_FRAMES:
                        continue
                    d = float(np.hypot(cx - tr.cx, cy - tr.cy))
                    if d < 0.6 * max(fw, tr.fw) and d < best_d:
                        best, best_d = tid, d
                if best < 0:
                    best, next_id = next_id, next_id + 1
                    tracks[best] = _Track(cx=cx, cy=cy, fw=fw, last=i)
                used.add(best)
                tr = tracks[best]
                act: float | None = None
                if mouth is not None and tr.mouth is not None and i - tr.last == 1:
                    m = float(np.abs(mouth - tr.mouth).mean())
                    e = float(np.abs(eyes - tr.eyes).mean()) if eyes is not None and tr.eyes is not None else 0.0
                    act = max(0.0, m - 0.6 * e)
                if fw >= MIN_EMBED_FACE_PX and len(tr.feats) < MAX_EMBEDS_PER_TRACK and i % 2 == 0:
                    feat = rec.feature(rec.alignCrop(img, f)).flatten().astype(np.float32)
                    tr.feats.append(feat / (np.linalg.norm(feat) + 1e-9))
                tr.cx, tr.cy, tr.fw, tr.last, tr.mouth, tr.eyes = cx, cy, fw, i, mouth, eyes
                current.append((best, (round(x / w, 4), round(y / h, 4), round(fw / w, 4), round(fh / h, 4)), act))
            raw_frames.append(current)
            i += 1
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if token is not None:
            token.unregister(proc.pid)
    if token is not None:
        token.raise_if_cancelled()

    identity = cluster_identities({tid: tr.feats for tid, tr in tracks.items()})
    boxes: list[dict[int, tuple[float, float, float, float]]] = []
    activity: list[dict[int, float]] = []
    for fr in raw_frames:
        tallest = max((b[3] for t, b, _ in fr if t in identity), default=0.0)
        bx: dict[int, tuple[float, float, float, float]] = {}
        ac: dict[int, float] = {}
        for tid, box, act in fr:
            person = identity.get(tid)
            if person is None or box[3] < PROMINENT_REL_H * tallest or person in bx:
                continue
            bx[person] = box
            if act is not None:
                ac[person] = act
        boxes.append(bx)
        activity.append(ac)
    return People(boxes=boxes, activity=activity, count=len(set(identity.values())))


def _probe_size(media_path: Path) -> tuple[int, int]:
    cap = cv2.VideoCapture(str(media_path))
    try:
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if w <= 0 or h <= 0:
        raise ValueError(f"cannot read the video size of {media_path}")
    return w, h


# =========================================================================== matching
def assign_voices(turns: list[tuple[float, float, int]], activity: list[dict[int, float]], start: float,
                  fps: float) -> dict[int, int]:
    """Voice → person. Evidence of (voice, person) = mean, over the frames where the voice talks and at least two
    people are measurable, of the person's lip motion (normalized by its own median) minus the mean of the
    others'. One person per voice; only clear winners (``MIN_EVIDENCE``, ``MIN_MARGIN``)."""
    n = len(activity)
    voice_at: list[int | None] = [None] * n
    for a, b, v in turns:
        for k in range(max(0, int((a - start) * fps)), min(n, int((b - start) * fps) + 1)):
            if voice_at[k] is None:
                voice_at[k] = v
    per_person: dict[int, list[float]] = {}
    for fr in activity:
        for p, act in fr.items():
            per_person.setdefault(p, []).append(act)
    norm = {p: float(np.median(v)) + 0.05 for p, v in per_person.items() if len(v) >= 5}
    sums: dict[int, dict[int, float]] = {}
    counts: dict[int, dict[int, int]] = {}
    for k, fr in enumerate(activity):
        voice = voice_at[k]
        vals = {p: a / norm[p] for p, a in fr.items() if p in norm}
        if voice is None or len(vals) < 2:
            continue
        total = sum(vals.values())
        for p, x in vals.items():
            rel = x - (total - x) / (len(vals) - 1)
            sums.setdefault(voice, {})[p] = sums.get(voice, {}).get(p, 0.0) + rel
            counts.setdefault(voice, {})[p] = counts.get(voice, {}).get(p, 0) + 1
    scored: list[tuple[float, int, int]] = []  # (evidence, voice, person)
    for v, by_p in sums.items():
        ev = sorted(((s / counts[v][p], p) for p, s in by_p.items() if counts[v][p] >= MIN_EVIDENCE_FRAMES),
                    reverse=True)
        if not ev:
            continue
        second = ev[1][0] if len(ev) > 1 else 0.0
        if ev[0][0] >= MIN_EVIDENCE and ev[0][0] - second >= MIN_MARGIN:
            scored.append((ev[0][0], v, ev[0][1]))
    mapping: dict[int, int] = {}
    taken: set[int] = set()
    for _ev, v, p in sorted(scored, reverse=True):
        if p not in taken:
            mapping[v] = p
            taken.add(p)
    return mapping
