"""Visual analysis over the analysis proxy (ARCHITECTURE §4, §7 Smart Crop).

A single sequential pass with ``cv2.VideoCapture`` (one decoded frame in memory at a time) computes, per sample
(default 5 Hz):

* ``motion``: mean absolute difference of blurred grayscale vs the previous decoded frame;
* ``sharpness``: variance of the Laplacian;
* ``brightness``: mean luma;
* ``colorfulness``: Hasler & Süsstrunk (2003) metric;
* faces: YuNet (``cv2.FaceDetectorYN``) boxes, normalized;
* a compact motion-energy map (32x18) and a spectral-residual saliency map (Hou & Zhang 2007, on a 64x36
  thumbnail). These maps are kept in memory only during the call (~3 KB per sample).

In parallel it accumulates temporal statistics on a coarse grid to find **static overlays** (game HUD, logos,
watermarks: low temporal variance + high edge density, persistent across the video) and **black bars**
(letterbox / pillarbox). After the pass, motion/sharpness/colorfulness are normalized robustly with
percentiles over the whole video and each sample gets an ``InterestPoint``:

1. faces (largest × most confident face; weight from its confidence);
2. else the motion-energy centroid with static overlays suppressed;
3. else the saliency centroid (static overlays suppressed);
4. else the frame center with weight 0.1.

``saliency_spread`` is the normalized spatial standard deviation of the combined interest map (motion +
saliency): high values mean the action is spread across the frame and a Fit / Split layout may work better.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from app.config import BACKEND_DIR
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.logging_setup import ctx
from app.schemas.analysis import InterestPoint, VisualSample, VisualSignals

log = logging.getLogger(__name__)

# OpenCV's stubs type every image as a generic ``MatLike``; these aliases document intent (dtype in comments).
Mat = NDArray[Any]  # uint8 image (BGR or gray)
FloatArray = NDArray[Any]  # float32 map
BoolArray = NDArray[Any]  # bool mask

YUNET_MODEL_PATH = BACKEND_DIR / "assets" / "models" / "face_detection_yunet_2023mar.onnx"

MOTION_GRID = (32, 18)  # (w, h) cells of the motion-energy map
SALIENCY_SIZE = (64, 36)  # (w, h) thumbnail for spectral-residual saliency
STATIC_GRID_MAX_W = 160  # static-overlay statistics are accumulated at <= this width
STATIC_CHUNK_S = 20.0  # max temporal chunk length for the static-overlay vote
STATIC_MIN_CHUNKS = 6  # shorter videos use shorter chunks so the vote still has several independent chunks
FACE_SCORE_THRESHOLD = 0.7
FACE_DETECT_WIDTH = 640  # detector input width (upscaled from a 320 px proxy: YuNet's smallest anchors ~10 px)
_PROGRESS_MIN_INTERVAL_S = 0.25
# a frame difference this large over most of the picture is a shot change, not motion
_CUT_MEAN_DIFF = 30.0
_CUT_CHANGED_FRACTION = 0.6
# absolute floors so a static video's codec noise is never stretched to "high motion" by normalization
_MOTION_FLOOR = 3.0
_SHARPNESS_FLOOR = 60.0
_COLORFULNESS_FLOOR = 25.0


# --------------------------------------------------------------------------- per-frame metrics
def colorfulness(bgr: Mat) -> float:
    """Hasler & Süsstrunk colorfulness (0 for grayscale, ~>100 for very saturated content)."""
    b, g, r = (c.astype(np.float32) for c in cv2.split(bgr))
    rg = r - g
    yb = 0.5 * (r + g) - b
    std = math.sqrt(float(rg.std()) ** 2 + float(yb.std()) ** 2)
    mean = math.sqrt(float(rg.mean()) ** 2 + float(yb.mean()) ** 2)
    return std + 0.3 * mean


def sharpness(gray: Mat) -> float:
    """Variance of the Laplacian (focus measure)."""
    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


def spectral_residual_saliency(gray: Mat) -> FloatArray:
    """Spectral-residual saliency map (Hou & Zhang 2007) at ``SALIENCY_SIZE``, normalized to 0-1."""
    thumb = cv2.resize(gray, SALIENCY_SIZE, interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    if float(thumb.std()) < 0.01:  # flat frame (black screen, solid color): nothing is salient
        return np.zeros((SALIENCY_SIZE[1], SALIENCY_SIZE[0]), np.float32)
    spectrum = np.fft.fft2(thumb)
    amp = np.abs(spectrum)
    # regularized log: exact spectral zeros (synthetic graphics, UI) would otherwise dominate the residual
    log_amp = np.log(amp + 0.1 * float(amp.mean()) + 1e-12).astype(np.float32)
    phase = np.angle(spectrum)
    residual = log_amp - cv2.blur(log_amp, (3, 3), borderType=cv2.BORDER_REPLICATE)
    sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * phase))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), sigmaX=2.5)
    lo, hi = float(sal.min()), float(sal.max())
    if hi - lo < 1e-12:
        return np.zeros((SALIENCY_SIZE[1], SALIENCY_SIZE[0]), np.float32)
    return ((sal - lo) / (hi - lo)).astype(np.float32)


def map_centroid(weights: FloatArray) -> tuple[float, float, float] | None:
    """Weighted centroid (normalized 0-1, cell centers) and normalized spread of a non-negative map.

    Spread = sqrt(var_x + var_y) / sqrt(1/6): 0 for a single point, ~1 for a uniform map.
    """
    total = float(weights.sum())
    if total <= 1e-9:
        return None
    h, w = weights.shape
    xs = (np.arange(w, dtype=np.float32) + 0.5) / w
    ys = (np.arange(h, dtype=np.float32) + 0.5) / h
    col = weights.sum(axis=0) / total
    row = weights.sum(axis=1) / total
    cx = float((col * xs).sum())
    cy = float((row * ys).sum())
    var = float((col * (xs - cx) ** 2).sum() + (row * (ys - cy) ** 2).sum())
    spread = min(1.0, math.sqrt(max(var, 0.0)) / math.sqrt(1.0 / 6.0))
    return cx, cy, spread


def _peaks(m: FloatArray) -> FloatArray:
    """Keep only the part of a map above its median (removes a uniform background floor)."""
    return np.clip(m - float(np.median(m)), 0.0, None).astype(np.float32)


# --------------------------------------------------------------------------- static overlays
@dataclass
class _StaticAccumulator:
    """Temporal statistics on a coarse grid to find persistent static overlays (HUD, logos) and black bars.

    The video is split in chunks of <= ``STATIC_CHUNK_S`` (at least ``STATIC_MIN_CHUNKS`` chunks when the
    video is long enough). Within a chunk a cell is an overlay *candidate* if an edge sits at the same place in
    almost every sample (HUD outlines, text) or if it is both steady (low temporal std) and textured (solid
    panels, logos). A chunk only votes if there is activity elsewhere and persistent edges cover little of the
    frame, so a static-camera shot (whose whole background is persistent) never turns into a "HUD". Cells that
    are candidates in >= 60 % of the voting chunks form the overlay mask (closed, holes filled, filtered by size
    and density). Black bars are
    found from the per-pixel temporal maximum: border rows/cols that are always dark.
    """

    width: int
    height: int
    chunk_samples: int
    n: int = 0
    s1: FloatArray = field(init=False)
    s2: FloatArray = field(init=False)
    edges: FloatArray = field(init=False)
    vmax: FloatArray = field(init=False)
    votes: FloatArray = field(init=False)
    voting_chunks: int = 0

    def __post_init__(self) -> None:
        shape = (self.height, self.width)
        self.s1 = np.zeros(shape, np.float32)
        self.s2 = np.zeros(shape, np.float32)
        self.edges = np.zeros(shape, np.float32)
        self.vmax = np.zeros(shape, np.float32)
        self.votes = np.zeros(shape, np.float32)

    def add(self, gray_small: Mat, edge_small: FloatArray) -> None:
        g = gray_small.astype(np.float32)
        self.s1 += g
        self.s2 += g * g
        self.edges += edge_small
        np.maximum(self.vmax, g, out=self.vmax)
        self.n += 1
        if self.n >= self.chunk_samples:
            self._close_chunk()

    def _close_chunk(self) -> None:
        n = self.n
        if n >= 3:
            mean = self.s1 / n
            std = np.sqrt(np.clip(self.s2 / n - mean * mean, 0.0, None))
            edge = self.edges / n
            static = std < 6.0
            # Overlay evidence: an edge at the same place in almost every sample (thin HUD outlines over moving
            # content: their pixels mix with the background, so their intensity std is not low), or a steady
            # textured patch (solid HUD panels, logos).
            candidate = (edge >= 0.85) | (static & (edge > 0.5))
            dynamic = std > 10.0
            # Only chunks with real activity and few persistent edges can tell overlays apart from a
            # static-camera background (whose edges would all be persistent too).
            if float(candidate.mean()) < 0.12 and float(dynamic.mean()) > 0.02:
                self.votes += candidate.astype(np.float32)
                self.voting_chunks += 1
        self.n = 0
        self.s1.fill(0)
        self.s2.fill(0)
        self.edges.fill(0)

    def finish(self) -> tuple[BoolArray, list[tuple[float, float, float, float]]]:
        """Return (suppression mask at grid resolution, normalized boxes of overlays + bars)."""
        if self.n >= max(3, self.chunk_samples // 3):
            self._close_chunk()
        h, w = self.height, self.width
        boxes: list[tuple[float, float, float, float]] = []
        mask = np.zeros((h, w), np.bool_)

        # black bars (letterbox / pillarbox): border rows/cols that never get bright
        if float(self.vmax.max()) > 0:
            dark_rows = np.percentile(self.vmax, 98, axis=1) < 28.0
            dark_cols = np.percentile(self.vmax, 98, axis=0) < 28.0
            top = _run_length(dark_rows)
            bottom = _run_length(dark_rows[::-1])
            left = _run_length(dark_cols)
            right = _run_length(dark_cols[::-1])
            if top + bottom < 0.8 * h:
                if top >= max(3, 0.04 * h):
                    mask[:top, :] = True
                    boxes.append((0.0, 0.0, 1.0, top / h))
                if bottom >= max(3, 0.04 * h):
                    mask[h - bottom :, :] = True
                    boxes.append((0.0, 1.0 - bottom / h, 1.0, bottom / h))
            if left + right < 0.8 * w:
                if left >= max(3, 0.04 * w):
                    mask[:, :left] = True
                    boxes.append((0.0, 0.0, left / w, 1.0))
                if right >= max(3, 0.04 * w):
                    mask[:, w - right :] = True
                    boxes.append((1.0 - right / w, 0.0, right / w, 1.0))

        # persistent static overlays
        if self.voting_chunks > 0:
            static = (self.votes / self.voting_chunks) >= 0.6
            static &= ~mask  # already explained by black bars
            static_u8: Mat = static.astype(np.uint8)
            k = max(3, round(w / 60)) | 1
            static_u8 = cv2.morphologyEx(static_u8, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
            static_u8 = _fill_holes(static_u8)
            n_lab, _labels, stats, _ = cv2.connectedComponentsWithStats(static_u8, connectivity=8)
            frame_area = float(h * w)
            for lab in range(1, n_lab):
                x, y, bw, bh, area = (int(v) for v in stats[lab])
                if area < 0.002 * frame_area or bw * bh > 0.25 * frame_area:
                    continue  # specks of noise / whole static backgrounds are not overlays
                if area < 0.25 * bw * bh:
                    continue  # sparse scatter, not a solid UI element
                mask[y : y + bh, x : x + bw] = True
                boxes.append((x / w, y / h, bw / w, bh / h))
        return mask, [tuple(round(v, 4) for v in b) for b in boxes]  # type: ignore[misc]


def _fill_holes(mask_u8: Mat) -> Mat:
    """Fill enclosed holes of a 0/1 mask (a HUD frame outline becomes a solid box)."""
    h, w = mask_u8.shape
    padded = np.zeros((h + 2, w + 2), np.uint8)
    padded[1:-1, 1:-1] = mask_u8
    flood = padded.copy()
    cv2.floodFill(flood, np.zeros((h + 4, w + 4), np.uint8), (0, 0), 1)
    holes = flood == 0
    padded[holes] = 1
    return padded[1:-1, 1:-1]


def _run_length(flags: BoolArray) -> int:
    """Number of leading True values."""
    if flags.size == 0 or not bool(flags[0]):
        return 0
    falses = np.flatnonzero(~flags)
    return int(falses[0]) if falses.size else int(flags.size)


# --------------------------------------------------------------------------- per-sample raw record
@dataclass
class _RawSample:
    t: float
    motion: float
    sharpness: float
    brightness: float
    colorfulness: float
    face_boxes: list[tuple[float, float, float, float]]
    face_scores: list[float]
    motion_map: FloatArray | None  # None on shot changes / first frame
    saliency: FloatArray


def _make_face_detector(width: int, height: int) -> tuple[cv2.FaceDetectorYN | None, float]:
    if not YUNET_MODEL_PATH.is_file():
        log.warning("YuNet model missing: face detection disabled", extra=ctx(path=str(YUNET_MODEL_PATH)))
        return None, 1.0
    scale = FACE_DETECT_WIDTH / width
    dw, dh = round(width * scale), max(1, round(height * scale))
    try:
        det = cv2.FaceDetectorYN.create(str(YUNET_MODEL_PATH), "", (dw, dh), FACE_SCORE_THRESHOLD, 0.3, 50)
    except cv2.error as exc:
        log.warning("YuNet could not be loaded: face detection disabled", extra=ctx(error=str(exc)))
        return None, 1.0
    return det, scale


def _detect_faces(
    det: cv2.FaceDetectorYN | None, scale: float, bgr: Mat
) -> tuple[list[tuple[float, float, float, float]], list[float]]:
    if det is None:
        return [], []
    h, w = bgr.shape[:2]
    img = cv2.resize(bgr, (round(w * scale), max(1, round(h * scale))), interpolation=cv2.INTER_LINEAR) \
        if scale != 1.0 else bgr
    _, faces = det.detect(img)
    if faces is None:
        return [], []
    dh, dw = img.shape[:2]
    boxes: list[tuple[float, float, float, float]] = []
    scores: list[float] = []
    for f in faces:
        x, y, fw, fh, score = float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[14])
        if score < FACE_SCORE_THRESHOLD or fw <= 1 or fh <= 1:
            continue
        x0, y0 = max(0.0, x), max(0.0, y)
        x1, y1 = min(float(dw), x + fw), min(float(dh), y + fh)
        if x1 <= x0 or y1 <= y0:
            continue
        boxes.append((round(x0 / dw, 4), round(y0 / dh, 4), round((x1 - x0) / dw, 4), round((y1 - y0) / dh, 4)))
        scores.append(round(score, 3))
    return boxes, scores


# --------------------------------------------------------------------------- main entry point
def analyze_visual(
    proxy: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    sample_rate: float = 5.0,
) -> VisualSignals:
    """Analyze the proxy in one sequential pass. Progress = frames decoded / total frames."""
    if sample_rate <= 0:
        raise AppError(ErrorCode.VALIDATION, f"sample_rate must be > 0 (got {sample_rate})")
    if not proxy.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Analysis proxy not found: {proxy}")
    cap = cv2.VideoCapture(str(proxy))
    if not cap.isOpened():
        raise AppError(ErrorCode.INVALID_MEDIA, f"Cannot open analysis proxy: {proxy}")
    started = time.monotonic()
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or width <= 0 or height <= 0:
            raise AppError(ErrorCode.INVALID_MEDIA, "Analysis proxy has invalid frame rate or size")
        eff_rate = min(sample_rate, fps)
        interval = 1.0 / eff_rate
        half_frame = 0.5 / fps

        static_w = min(width, STATIC_GRID_MAX_W)
        static_h = max(2, round(height * static_w / width))
        video_s = total / fps if total > 0 else STATIC_CHUNK_S * STATIC_MIN_CHUNKS
        chunk_s = min(STATIC_CHUNK_S, max(2.0, video_s / STATIC_MIN_CHUNKS))
        acc = _StaticAccumulator(static_w, static_h, chunk_samples=max(5, round(chunk_s * eff_rate)))
        det, det_scale = _make_face_detector(width, height)

        raws: list[_RawSample] = []
        prev_blur: Mat | None = None
        next_t = 0.0
        idx = 0
        last_report = 0.0
        while True:
            if token is not None:
                token.raise_if_cancelled()
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            t = idx / fps
            idx += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            blur = cv2.GaussianBlur(gray, (5, 5), 0)
            if t + half_frame >= next_t:
                while next_t <= t + half_frame:
                    next_t += interval
                raws.append(_analyze_sample(t, frame, gray, blur, prev_blur, det, det_scale))
                small = cv2.resize(gray, (static_w, static_h), interpolation=cv2.INTER_AREA)
                gx = cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3)
                gy = cv2.Sobel(small, cv2.CV_32F, 0, 1, ksize=3)
                acc.add(small, (cv2.magnitude(gx, gy) > 60.0).astype(np.float32))
            prev_blur = blur
            now = time.monotonic()
            if now - last_report >= _PROGRESS_MIN_INTERVAL_S:
                last_report = now
                progress(min(0.99, idx / total) if total > 0 else 0.0, "Analyzing visuals")
    finally:
        cap.release()

    if not raws:
        raise AppError(ErrorCode.INVALID_MEDIA, "Analysis proxy has no decodable frames")
    static_mask, static_boxes = acc.finish()
    samples = _finalize(raws, static_mask)
    progress(1.0, "Analyzing visuals")
    elapsed = time.monotonic() - started
    log.info(
        "visual analysis done",
        extra=ctx(proxy=str(proxy), frames=idx, samples=len(samples), seconds=round(elapsed, 2),
                  video_seconds=round(idx / fps, 1), static_boxes=len(static_boxes),
                  faces_samples=sum(1 for s in samples if s.faces)),
    )
    return VisualSignals(
        sample_rate=round(eff_rate, 4), width=width, height=height,
        static_mask_bbox=static_boxes, samples=samples,
    )


def _analyze_sample(
    t: float,
    frame: Mat,
    gray: Mat,
    blur: Mat,
    prev_blur: Mat | None,
    det: cv2.FaceDetectorYN | None,
    det_scale: float,
) -> _RawSample:
    motion = 0.0
    motion_map: FloatArray | None = None
    if prev_blur is not None:
        diff = cv2.absdiff(blur, prev_blur)
        motion = float(diff.mean())
        changed = float(np.count_nonzero(diff > 25)) / diff.size
        if not (motion > _CUT_MEAN_DIFF and changed > _CUT_CHANGED_FRACTION):
            energy = np.where(diff > 6, diff, 0).astype(np.float32)  # drop codec noise
            motion_map = cv2.resize(energy, MOTION_GRID, interpolation=cv2.INTER_AREA)
        else:
            motion = 0.0  # a shot change is not on-screen motion
    boxes, scores = _detect_faces(det, det_scale, frame)
    return _RawSample(
        t=round(t, 3),
        motion=motion,
        sharpness=sharpness(gray),
        brightness=float(gray.mean()) / 255.0,
        colorfulness=colorfulness(frame),
        face_boxes=boxes,
        face_scores=scores,
        motion_map=motion_map,
        saliency=spectral_residual_saliency(gray),
    )


def _robust_scale(values: NDArray[np.float64], floor: float) -> NDArray[np.float64]:
    """Map raw values to 0-1 dividing by the 95th percentile (never below an absolute ``floor``)."""
    if values.size == 0:
        return values
    denom = max(float(np.percentile(values, 95)), floor)
    return np.clip(values / denom, 0.0, 1.0)


def _finalize(raws: list[_RawSample], static_mask: BoolArray) -> list[VisualSample]:
    motion_n = _robust_scale(np.array([r.motion for r in raws], np.float64), _MOTION_FLOOR)
    sharp_n = _robust_scale(np.array([r.sharpness for r in raws], np.float64), _SHARPNESS_FLOOR)
    color_n = _robust_scale(np.array([r.colorfulness for r in raws], np.float64), _COLORFULNESS_FLOOR)

    keep_motion = 1.0 - cv2.resize(static_mask.astype(np.float32), MOTION_GRID, interpolation=cv2.INTER_AREA)
    keep_motion = (keep_motion > 0.5).astype(np.float32)
    keep_sal = 1.0 - cv2.resize(static_mask.astype(np.float32), SALIENCY_SIZE, interpolation=cv2.INTER_AREA)
    keep_sal = (keep_sal > 0.5).astype(np.float32)

    out: list[VisualSample] = []
    for i, r in enumerate(raws):
        sal = _peaks(r.saliency * keep_sal)
        mot = _peaks(r.motion_map * keep_motion) if r.motion_map is not None else None
        interest, spread = _interest(r, float(motion_n[i]), mot, sal)
        out.append(
            VisualSample(
                t=r.t,
                motion=round(float(motion_n[i]), 4),
                sharpness=round(float(sharp_n[i]), 4),
                brightness=round(r.brightness, 4),
                colorfulness=round(float(color_n[i]), 4),
                faces=len(r.face_boxes),
                face_boxes=r.face_boxes,
                interest=interest,
                saliency_spread=round(spread, 4),
            )
        )
    return out


def _interest(
    r: _RawSample, motion_norm: float, mot: FloatArray | None, sal: FloatArray
) -> tuple[InterestPoint, float]:
    mot_info = map_centroid(mot) if (mot is not None and motion_norm >= 0.08) else None
    spread = interest_spread(
        sal=sal,
        motion=mot if mot_info is not None else None,
        face_boxes=r.face_boxes,
        face_scores=r.face_scores,
    )

    # 1) faces: the largest × most confident face
    if r.face_boxes:
        best = max(range(len(r.face_boxes)), key=lambda k: r.face_boxes[k][2] * r.face_boxes[k][3] * r.face_scores[k])
        x, y, w, h = r.face_boxes[best]
        return InterestPoint(x=_c(x + w / 2), y=_c(y + h / 2), weight=round(_c(r.face_scores[best]), 3)), spread

    # 2) motion-energy centroid (static overlays already suppressed); global camera motion is too spread out
    if mot_info is not None and mot_info[2] < 0.75:
        cx, cy, mspread = mot_info
        weight = 0.3 + 0.5 * min(1.0, motion_norm) * (1.0 - mspread)
        return InterestPoint(x=_c(cx), y=_c(cy), weight=round(_c(weight), 3)), spread

    # 3) spectral-residual saliency centroid
    sal_info = map_centroid(sal)
    if sal_info is not None:
        cx, cy, sspread = sal_info
        weight = 0.15 + 0.25 * (1.0 - sspread)
        return InterestPoint(x=_c(cx), y=_c(cy), weight=round(_c(weight), 3)), spread

    # 4) nothing stands out (flat frame)
    return InterestPoint(x=0.5, y=0.5, weight=0.1), spread


def interest_spread(
    *,
    sal: FloatArray,
    motion: FloatArray | None,
    face_boxes: list[tuple[float, float, float, float]],
    face_scores: list[float],
) -> float:
    """Normalized spatial spread (0-1) of the combined interest map (faces + motion + saliency).

    Each component is normalized to unit mass and mixed (faces 0.5, motion 0.3, saliency 0.2, renormalized
    over the available components); only the top 15 % of cells are kept so the background floor does not
    inflate the measure. ~0.1-0.3: one compact subject; >0.6: action spread across the frame.
    """
    gw, gh = MOTION_GRID
    parts: list[tuple[float, FloatArray]] = []
    if face_boxes:
        fm = np.zeros((gh, gw), np.float32)
        for (x, y, w, h), sc in zip(face_boxes, face_scores, strict=True):
            x0, y0 = int(x * gw), int(y * gh)
            x1, y1 = max(x0 + 1, math.ceil((x + w) * gw)), max(y0 + 1, math.ceil((y + h) * gh))
            fm[y0:y1, x0:x1] += sc
        parts.append((0.5, fm))
    if motion is not None and float(motion.sum()) > 1e-9:
        parts.append((0.3, motion))
    sal_small = cv2.resize(sal, MOTION_GRID, interpolation=cv2.INTER_AREA)
    if float(sal_small.sum()) > 1e-9:
        parts.append((0.2, sal_small))
    if not parts:
        return 0.0
    wsum = sum(w for w, _ in parts)
    combined = np.zeros((gh, gw), np.float32)
    for w, m in parts:
        combined += (w / wsum) * (m / float(m.sum()))
    top = np.clip(combined - float(np.percentile(combined, 85)), 0.0, None).astype(np.float32)
    info = map_centroid(top)
    return info[2] if info else 0.0


def _c(v: float) -> float:
    return float(min(1.0, max(0.0, v)))
