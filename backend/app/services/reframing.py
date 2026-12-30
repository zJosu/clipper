"""Reframing: crop geometry shared with the frontend, Smart Crop camera planning and FFmpeg video filters.

The crop geometry implements EXACTLY the formula of ARCHITECTURE Appendix B (mirrored by
``frontend/src/lib/geometry.ts``). ``round`` there means JavaScript ``Math.round`` (half up), so it is implemented
as ``floor(v + 0.5)`` here and in the FFmpeg expressions, never with Python's banker's rounding.
"""

from __future__ import annotations

import itertools
import logging
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.errors import AppError, ErrorCode
from app.logging_setup import ctx
from app.schemas.analysis import SpeakerTrack, VisualSample, VisualSignals
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.editing import CropKeyframe, ReframePlan, SplitRegion

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- smart camera tuning
DEAD_ZONE = 0.08  # fraction of the source width/height: targets closer than this to the camera are ignored
MAX_SPEED = 0.20  # max camera speed, fraction of the source dimension per second
MAX_ACCEL = 0.40  # fraction / s² → reaches full speed in 0.5 s (eased start)
EASE_GAIN = 2.0  # 1/s, speed ∝ remaining distance near the target (eased stop)
SETTLE_EPS = 0.01  # a move ends when the camera is this close to its target
MIN_HOLD_S = 1.0  # minimum still time after a move (unless the target jumps far away)
MEDIAN_WINDOW_S = 1.0  # temporal (weighted) median filter width
MIN_KEYFRAME_GAP_S = 0.5
MAX_KEYFRAMES = 60
RDP_EPSILON = 0.004  # normalized position tolerance of the keyframe simplification
SPEAKER_MIN_SHOT_S = 1.5  # speaker shots shorter than this are absorbed (no cut for a quick "yes")
SPEAKER_SHOT_KEYFRAMES = 8  # camera keyframes inside one speaker shot (it still follows the person smoothly)
GLIDE_LEAD_S = 0.2  # the camera starts moving this long before the new speaker's turn begins
GLIDE_MIN_S = 0.7  # a glide between two speakers lasts at least this long...
GLIDE_PER_WIDTH_S = 2.0  # ...plus this many seconds per unit of travelled source width...
GLIDE_MAX_S = 1.4  # ...and never more than this
GLIDE_STEPS = 6  # keyframes of one glide: FFmpeg interpolates linearly, so the ease is baked into the samples
CAMERA_CUT_JUMP = 0.10  # a person's face jumping this far between two analysis frames = the source switched camera
CAMERA_CUT_MATCH_S = 0.6  # a speaker change this close to a camera cut of the source is a cut too, not a pan
CUT_HOLD_S = 0.001  # keyframe just before a cut holds the previous framing (FFmpeg / preview interpolate linearly)
GROUP_MIN_REL_H = 0.55  # a face this tall relative to the tallest one belongs to the conversation
GROUP_FIT = 0.95  # the group fits when its faces span at most this share of the crop width
GROUP_MIN_SHARE = 0.6  # conversation mode: the group fits in at least this share of the samples showing it
GROUP_MAX_OVERFLOW = 1.15  # ...and is framed as a group up to this span (faces may touch the edges briefly)
HIGH_SPREAD = 0.6  # saliency_spread above this = interest spread over the frame


# --------------------------------------------------------------------------- shared geometry
def js_round(v: float) -> int:
    """JavaScript ``Math.round`` (round half towards +inf)."""
    return math.floor(v + 0.5)


def _reduce(aw: int, ah: int) -> tuple[int, int]:
    g = math.gcd(aw, ah) or 1
    return aw // g, ah // g


def crop_size_for_ratio(src_w: int, src_h: int, aw: int, ah: int, zoom: float = 1.0) -> tuple[int, int]:
    """Crop window (cw, ch) for an arbitrary target ratio ``aw:ah`` (Appendix B)."""
    if src_w <= 0 or src_h <= 0 or aw <= 0 or ah <= 0:
        raise AppError(ErrorCode.VALIDATION, f"Invalid crop geometry {src_w}x{src_h} → {aw}:{ah}")
    zoom = max(1.0, float(zoom))
    if src_w * ah > src_h * aw:
        ch: float = src_h
        cw: float = src_h * aw / ah
    else:
        cw = src_w
        ch = src_w * ah / aw
    cw = cw / zoom
    ch = ch / zoom
    icw = 2 * math.floor(cw / 2)
    ich = 2 * math.floor(ch / 2)
    return max(2, icw), max(2, ich)


def crop_size(src_w: int, src_h: int, aspect: AspectRatio, zoom: float = 1.0) -> tuple[int, int]:
    aw, ah = aspect.ratio
    return crop_size_for_ratio(src_w, src_h, aw, ah, zoom)


def crop_rect(src_w: int, src_h: int, cw: int, ch: int, cx: float, cy: float) -> tuple[int, int]:
    """Top-left (x, y) of a ``cw``×``ch`` window centered at normalized (cx, cy), clamped inside the source."""
    x = min(max(js_round(cx * src_w - cw / 2), 0), src_w - cw)
    y = min(max(js_round(cy * src_h - ch / 2), 0), src_h - ch)
    return x, y


def interpolate_center(keyframes: Sequence[CropKeyframe], t: float) -> tuple[float, float]:
    """Normalized crop center at clip time ``t``: linear between keyframes, extremes held outside."""
    if not keyframes:
        return 0.5, 0.5
    kfs = sorted(keyframes, key=lambda k: k.t)
    if t <= kfs[0].t:
        return kfs[0].x, kfs[0].y
    if t >= kfs[-1].t:
        return kfs[-1].x, kfs[-1].y
    for a, b in itertools.pairwise(kfs):
        if a.t <= t < b.t:
            if b.t - a.t <= 0:
                return b.x, b.y
            f = (t - a.t) / (b.t - a.t)
            return a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f
    return kfs[-1].x, kfs[-1].y


@dataclass(frozen=True)
class CropAt:
    x: int
    y: int
    w: int
    h: int


def crop_at(plan: ReframePlan, src_w: int, src_h: int, aw: int, ah: int, t: float) -> CropAt:
    """Exact crop window FFmpeg applies at clip time ``t`` for CENTER / SMART / MANUAL plans."""
    cw, ch = crop_size_for_ratio(src_w, src_h, aw, ah, plan.zoom)
    cx, cy = interpolate_center(_effective_keyframes(plan), t)
    x, y = crop_rect(src_w, src_h, cw, ch, cx, cy)
    return CropAt(x, y, cw, ch)


def _effective_keyframes(plan: ReframePlan) -> list[CropKeyframe]:
    if plan.method == ReframeMethod.CENTER or not plan.keyframes:
        return [CropKeyframe(t=0, x=0.5, y=0.5)]
    return sorted(plan.keyframes, key=lambda k: k.t)


# --------------------------------------------------------------------------- planning
def _center_plan(method: ReframeMethod, source: str | None = None) -> ReframePlan:
    return ReframePlan(method=method, keyframes=[CropKeyframe(t=0, x=0.5, y=0.5)], source=source)


def _samples_in(visual: VisualSignals | None, start: float, end: float) -> list[VisualSample]:
    if visual is None:
        return []
    return sorted((s for s in visual.samples if start - 1e-6 <= s.t <= end + 1e-6), key=lambda s: s.t)


def plan_reframe(
    method: ReframeMethod,
    start: float,
    end: float,
    visual: VisualSignals | None,
    src_w: int,
    src_h: int,
    aspect: AspectRatio,
    speakers: SpeakerTrack | None = None,
) -> ReframePlan:
    """Initial reframe plan for a clip. Keyframe times are clip-relative.

    ``speakers`` (Smart only, optional): active-speaker analysis of the range; when the people of a conversation
    do not fit in the frame together, the camera cuts to whoever is talking."""
    if end <= start:
        raise AppError(ErrorCode.VALIDATION, f"Invalid clip range {start}–{end}")
    if method in (ReframeMethod.CENTER, ReframeMethod.MANUAL):
        return _center_plan(method)
    if method == ReframeMethod.FIT:
        return ReframePlan(method=ReframeMethod.FIT, keyframes=[])
    samples = _samples_in(visual, start, end)
    if method == ReframeMethod.SPLIT:
        return _plan_split(samples, aspect, src_w / src_h)
    return _plan_smart(samples, start, end, src_w, src_h, aspect, speakers)


# ----- smart
def _weighted_median(values: Sequence[float], weights: Sequence[float]) -> float:
    pairs = sorted(zip(values, weights, strict=True))
    total = sum(w for _, w in pairs)
    if total <= 0:
        return pairs[len(pairs) // 2][0]
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0]


def median_filter(ts: Sequence[float], vals: Sequence[float], weights: Sequence[float],
                  window_s: float = MEDIAN_WINDOW_S) -> list[float]:
    """Confidence-weighted temporal median (window centered on each sample)."""
    out: list[float] = []
    half = window_s / 2
    lo = 0
    n = len(ts)
    for i in range(n):
        while ts[lo] < ts[i] - half:
            lo += 1
        hi = i
        while hi + 1 < n and ts[hi + 1] <= ts[i] + half:
            hi += 1
        out.append(_weighted_median(vals[lo:hi + 1], weights[lo:hi + 1]))
    return out


def moving_average(ts: Sequence[float], vals: Sequence[float], weights: Sequence[float],
                   window_s: float = MEDIAN_WINDOW_S) -> list[float]:
    """Confidence-weighted centered moving average (removes residual alternation left by the median)."""
    out: list[float] = []
    half = window_s / 2
    n = len(ts)
    lo = 0
    for i in range(n):
        while ts[lo] < ts[i] - half:
            lo += 1
        hi = i
        while hi + 1 < n and ts[hi + 1] <= ts[i] + half:
            hi += 1
        wsum = sum(weights[lo:hi + 1])
        out.append(sum(v * w for v, w in zip(vals[lo:hi + 1], weights[lo:hi + 1], strict=True)) / wsum
                   if wsum > 0 else vals[i])
    return out


def simulate_camera(ts: Sequence[float], targets: Sequence[float], lo: float, hi: float,
                    start_pos: float | None = None, dead_zone: float = DEAD_ZONE,
                    max_speed: float = MAX_SPEED) -> list[float]:
    """Virtual camera operator on one axis.

    * HOLD while the target stays inside ±``dead_zone`` of the camera (and for at least ``MIN_HOLD_S`` after a
      move unless the target jumps beyond twice the dead zone) → prefers holding still.
    * MOVE towards the target with eased acceleration (``MAX_ACCEL``) and deceleration (speed ∝ remaining
      distance), never faster than ``max_speed``. If the target swings back behind the camera within half the
      dead zone, the camera eases to a stop instead of chasing small corrections.

    Positions are clamped to the reachable range [lo, hi] (crop window fully inside the frame)."""
    if not ts:
        return []
    clamp = lambda v: min(max(v, lo), hi)  # noqa: E731
    pos = clamp(targets[0] if start_pos is None else start_pos)
    vel = 0.0
    moving = False
    last_stop = ts[0] - MIN_HOLD_S
    out = [pos]
    for i in range(1, len(ts)):
        dt = max(1e-3, ts[i] - ts[i - 1])
        tgt = clamp(targets[i])
        err = tgt - pos
        if not moving and abs(err) > dead_zone and (ts[i] - last_stop >= MIN_HOLD_S or abs(err) > 2 * dead_zone):
            moving = True
        if moving:
            # target swung back behind the camera, close by: ease to a stop instead of chasing it
            settling = abs(err) < dead_zone / 2 and vel * err < 0
            desired = 0.0 if settling else math.copysign(min(max_speed, EASE_GAIN * abs(err)), err)
            dv = max(-MAX_ACCEL * dt, min(MAX_ACCEL * dt, desired - vel))
            vel = max(-max_speed, min(max_speed, vel + dv))
            step = vel * dt
            if abs(err) < SETTLE_EPS or (step != 0 and math.copysign(1, step) == math.copysign(1, err)
                                         and abs(step) >= abs(err)):
                pos, vel, moving, last_stop = tgt, 0.0, False, ts[i]  # arrived (no overshoot)
            else:
                pos = clamp(pos + step)
                if settling and abs(vel) < 1e-3:
                    vel, moving, last_stop = 0.0, False, ts[i]
        out.append(pos)
    return out


def _rdp(points: list[tuple[float, float, float]], eps: float) -> list[tuple[float, float, float]]:
    """Ramer–Douglas–Peucker on (t, x, y) using the max position deviation vs. linear interpolation in t."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ta, xa, ya = points[a]
        tb, xb, yb = points[b]
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            t, x, y = points[i]
            f = (t - ta) / (tb - ta) if tb > ta else 0.0
            d = max(abs(x - (xa + (xb - xa) * f)), abs(y - (ya + (yb - ya) * f)))
            if d > best:
                best, idx = d, i
        if idx >= 0 and best > eps:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(points, keep, strict=True) if k]


def path_to_keyframes(ts: Sequence[float], xs: Sequence[float], ys: Sequence[float],
                      max_keyframes: int = MAX_KEYFRAMES,
                      min_gap: float = MIN_KEYFRAME_GAP_S) -> list[CropKeyframe]:
    """Turn a sampled camera path into sparse keyframes at its change points.

    Every keyframe is a point of the original path, so the average speed between consecutive keyframes never
    exceeds the path's max speed."""
    if not ts:
        return [CropKeyframe(t=0, x=0.5, y=0.5)]
    pts = [(float(t), float(x), float(y)) for t, x, y in zip(ts, xs, ys, strict=True)]
    # drop the interior of constant runs: keep only the run start and end (change points)
    compact: list[tuple[float, float, float]] = [pts[0]]
    for i in range(1, len(pts)):
        nxt = pts[i + 1] if i + 1 < len(pts) else None
        same_prev = abs(pts[i][1] - pts[i - 1][1]) < 1e-9 and abs(pts[i][2] - pts[i - 1][2]) < 1e-9
        same_next = nxt is not None and abs(nxt[1] - pts[i][1]) < 1e-9 and abs(nxt[2] - pts[i][2]) < 1e-9
        if not (same_prev and same_next):
            compact.append(pts[i])
    if all(abs(p[1] - compact[0][1]) < 1e-9 and abs(p[2] - compact[0][2]) < 1e-9 for p in compact):
        return [CropKeyframe(t=0, x=_q(compact[0][1]), y=_q(compact[0][2]))]
    eps = RDP_EPSILON
    while True:
        simp = _rdp(compact, eps)
        spaced: list[tuple[float, float, float]] = [simp[0]]
        for p in simp[1:]:
            if p[0] - spaced[-1][0] >= min_gap:
                spaced.append(p)
            elif p is simp[-1]:
                # keep the final resting position; replace the too-close previous point unless it is the first
                if len(spaced) > 1:
                    spaced[-1] = p
                elif p[0] - spaced[0][0] > 0:
                    spaced.append(p)
        if len(spaced) <= max_keyframes:
            break
        eps *= 1.6
    kfs = [CropKeyframe(t=_q(t), x=_q(x), y=_q(y)) for t, x, y in spaced]
    # Normalize the first keyframe to t=0 (positions before it are held anyway)
    kfs[0] = CropKeyframe(t=0, x=kfs[0].x, y=kfs[0].y)
    return kfs


def _q(v: float) -> float:
    return round(float(v), 4)


def _face_center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    x, y, w, h = box
    return x + w / 2, y + h / 2


def group_extent(boxes: Sequence[tuple[float, float, float, float]]) -> tuple[float, float, float] | None:
    """(left, right, center y) of the prominent faces (interviews, podcasts, two-shots); ``None`` with fewer than
    two. Prominent = at least ``GROUP_MIN_REL_H`` of the tallest face, so people walking in the background do not
    count."""
    if len(boxes) < 2:
        return None
    tallest = max(b[3] for b in boxes)
    group = [b for b in boxes if b[3] >= GROUP_MIN_REL_H * tallest]
    if len(group) < 2:
        return None
    return (min(b[0] for b in group), max(b[0] + b[2] for b in group),
            sum(_face_center(b)[1] for b in group) / len(group))


def group_target(boxes: Sequence[tuple[float, float, float, float]], crop_w: float,
                 fit: float = GROUP_FIT) -> tuple[float, float] | None:
    """Center of the prominent faces when they all fit in a crop ``crop_w`` wide (normalized), else ``None``."""
    ext = group_extent(boxes)
    if ext is None or ext[1] - ext[0] > crop_w * fit:
        return None
    return (ext[0] + ext[1]) / 2, ext[2]


def _conversation(samples: Sequence[VisualSample], half_w: float
                  ) -> tuple[list[tuple[float, float, float] | None], bool, bool]:
    """(group extent per sample, conversation that fits in the crop, conversation that does NOT fit)."""
    extents = [group_extent(s.face_boxes) for s in samples]
    multi = [e for e in extents if e is not None]
    if not samples or len(multi) < 0.3 * len(samples):
        return extents, False, False
    fitting = sum(1 for e in multi if e[1] - e[0] <= 2 * half_w * GROUP_FIT)
    fits = fitting >= GROUP_MIN_SHARE * len(multi)
    return extents, fits, not fits


def wants_speakers(visual: VisualSignals | None, start: float, end: float, src_w: int, src_h: int,
                   aspect: AspectRatio) -> bool:
    """Whether a Smart plan of this range would use an active-speaker analysis: several people talking who do not
    fit in the frame together (callers skip the costly analysis otherwise)."""
    samples = _samples_in(visual, start, end)
    if len(samples) < 2:
        return False
    cw, _ch = crop_size(src_w, src_h, aspect)
    return _conversation(samples, cw / (2 * src_w))[2]


def speaker_shots(track: SpeakerTrack, start: float, end: float,
                  min_shot: float = SPEAKER_MIN_SHOT_S) -> list[tuple[float, float, int]]:
    """(start, end, person) shots in clip time: who to show, following the matched voices. Silences and unmatched
    voices keep the current shot; shots shorter than ``min_shot`` are absorbed by the previous one."""
    n = len(track.frames)
    if n == 0 or end <= start:
        return []
    dt = 1.0 / track.fps
    active: list[int | None] = []
    for k in range(n):
        t = track.start + k * dt
        who = None
        for turn in track.turns:
            if turn.person is not None and turn.start <= t < turn.end:
                visible = any(pb.person == turn.person for pb in track.frames[k])
                if visible:
                    who = turn.person
                    break
        active.append(who)
    first = next((p for p in active if p is not None), None)
    if first is None:
        return []
    runs: list[list[float | int]] = []  # [start, end, person] in clip time
    current = first
    for k, p in enumerate(active):
        if p is not None:
            current = p
        t0 = max(0.0, track.start + k * dt - start)
        t1 = min(end - start, t0 + dt)
        if t1 <= t0:
            continue
        if runs and runs[-1][2] == current:
            runs[-1][1] = t1
        else:
            runs.append([t0, t1, current])
    if not runs:
        return []
    runs[0][0] = 0.0
    runs[-1][1] = end - start
    merged: list[list[float | int]] = []
    for r in runs:
        if merged and (r[1] - r[0] < min_shot or merged[-1][2] == r[2]):
            merged[-1][1] = r[1]  # too short (or same person again): keep the previous shot
        elif not merged and r[1] - r[0] < min_shot and len(runs) > 1:
            merged.append([r[0], r[1], r[2]])  # resolved below with the next shot
        else:
            merged.append(list(r))
    if len(merged) > 1 and merged[0][1] - merged[0][0] < min_shot:
        merged[1][0] = 0.0
        merged.pop(0)
    return [(round(float(a), 3), round(float(b), 3), int(p)) for a, b, p in merged]


def camera_cuts(track: SpeakerTrack, start: float, end: float) -> list[float]:
    """Clip-time moments where the source video itself switches camera: every visible face jumps at once between two
    analysis frames (people only walk a few percent of the frame in 0.08 s), or nobody is recognised any more."""
    cuts: list[float] = []
    for k in range(1, len(track.frames)):
        prev = {pb.person: pb for pb in track.frames[k - 1]}
        cur = track.frames[k]
        if not prev or not cur:
            continue
        jumps = []
        for pb in cur:
            before = prev.get(pb.person)
            if before is not None:
                dx = abs((pb.x + pb.w / 2) - (before.x + before.w / 2))
                dy = abs((pb.y + pb.h / 2) - (before.y + before.h / 2))
                scale = max(pb.w, before.w) / max(1e-6, min(pb.w, before.w))
                jumps.append(max(dx, dy) > CAMERA_CUT_JUMP or scale > 1.4)
        if all(jumps):  # every shared face jumped, or nobody is in common: a different shot
            cuts.append(track.start + k / track.fps - start)
    return [t for t in cuts if 0 < t < end - start]


def _smoothstep(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


def _glide(keyframes: list[CropKeyframe], shot: list[CropKeyframe], t0: float, t1: float) -> list[CropKeyframe]:
    """Keyframes of a camera move from where ``keyframes`` leaves the camera to the new speaker's framing: it starts
    ``GLIDE_LEAD_S`` before the turn (people begin to look/lean before talking), eases in and out, and arrives
    inside the new shot. ``keyframes`` is trimmed at the start of the move; ``shot`` (clip time) follows."""
    ts = max(keyframes[0].t + 0.01, t0 - GLIDE_LEAD_S)
    sx, sy = interpolate_center(keyframes, ts)
    dist = max(abs(shot[0].x - sx), abs(shot[0].y - sy))
    dur = min(GLIDE_MAX_S, GLIDE_MIN_S + GLIDE_PER_WIDTH_S * dist, max(0.3, (t1 - ts) * 0.8))
    ta = ts + dur
    ex, ey = interpolate_center(shot, ta)
    out = [k for k in keyframes if k.t < ts]
    out.append(CropKeyframe(t=_q(ts), x=sx, y=sy))
    for i in range(1, GLIDE_STEPS + 1):
        e = _smoothstep(i / GLIDE_STEPS)
        out.append(CropKeyframe(t=_q(ts + dur * i / GLIDE_STEPS), x=_q(sx + (ex - sx) * e), y=_q(sy + (ey - sy) * e)))
    out.extend(k for k in shot if k.t > ta)
    return out


def _plan_speakers(track: SpeakerTrack, start: float, end: float, lo_x: float, hi_x: float, lo_y: float,
                   hi_y: float) -> list[CropKeyframe] | None:
    """Keyframes that move to the person talking: a smooth glide when the source stays on the same camera, a cut when
    the source itself cuts (and they follow the person smoothly within a shot)."""
    shots = speaker_shots(track, start, end)
    if len(shots) < 2:
        return None  # one person all along: the regular Smart plan does the same, with more signals
    keyframes: list[CropKeyframe] = []
    cuts = camera_cuts(track, start, end)
    for t0, t1, person in shots:
        ts: list[float] = []
        xs: list[float] = []
        ys: list[float] = []
        for k, frame in enumerate(track.frames):
            t = track.start + k / track.fps - start
            if t < t0 or t >= t1:
                continue
            box = next((pb for pb in frame if pb.person == person), None)
            if box is not None:
                ts.append(t - t0)
                xs.append(min(max(box.x + box.w / 2, 0.0), 1.0))
                ys.append(min(max(box.y + box.h / 2, 0.0), 1.0))
        if not ts:
            continue
        ws = [1.0] * len(ts)
        fx = moving_average(ts, median_filter(ts, xs, ws), ws)
        fy = moving_average(ts, median_filter(ts, ys, ws), ws)
        px = simulate_camera(ts, fx, lo_x, hi_x, start_pos=fx[0])
        py = simulate_camera(ts, fy, lo_y, hi_y, start_pos=fy[0])
        shot = path_to_keyframes(ts, px, py, max_keyframes=SPEAKER_SHOT_KEYFRAMES)
        shot_abs = [CropKeyframe(t=_q(t0 + k.t), x=k.x, y=k.y) for k in shot]
        if keyframes and not any(abs(c - t0) <= CAMERA_CUT_MATCH_S for c in cuts):
            keyframes = _glide(keyframes, shot_abs, t0, t1)  # same camera: pan to them like an operator would
            continue
        if keyframes:  # the source cut to another camera here: so do we
            prev = keyframes[-1]
            hold = round(t0 - CUT_HOLD_S, 3)
            if hold > prev.t:
                keyframes.append(CropKeyframe(t=hold, x=prev.x, y=prev.y))
        keyframes.extend(shot_abs)
    if len(keyframes) < 2:
        return None
    keyframes[0] = CropKeyframe(t=0, x=keyframes[0].x, y=keyframes[0].y)
    return keyframes


def _plan_smart(samples: list[VisualSample], start: float, end: float, src_w: int, src_h: int,
                aspect: AspectRatio, speakers: SpeakerTrack | None = None) -> ReframePlan:
    if len(samples) < 2:
        log.info("smart reframe: not enough visual samples, using center", extra=ctx(start=start, end=end))
        return _center_plan(ReframeMethod.SMART, source="center")
    cw, ch = crop_size(src_w, src_h, aspect)
    half_w, half_h = cw / (2 * src_w), ch / (2 * src_h)
    lo_x, hi_x = half_w, 1 - half_w
    lo_y, hi_y = half_h, 1 - half_h

    n = len(samples)
    with_faces = sum(1 for s in samples if s.faces > 0)
    high_spread = sum(1 for s in samples if s.saliency_spread >= HIGH_SPREAD)
    far_pairs = 0
    for s in samples:
        if len(s.face_boxes) >= 2:
            big = sorted(s.face_boxes, key=lambda b: b[2] * b[3], reverse=True)[:2]
            if abs(_face_center(big[0])[0] - _face_center(big[1])[0]) > 2 * half_w * 0.8:
                far_pairs += 1
    two_shot = high_spread > n / 2 and far_pairs >= max(2, 0.3 * n)

    ts: list[float] = []
    xs: list[float] = []
    ys: list[float] = []
    ws: list[float] = []
    # conversation: two or more prominent faces that fit in the crop most of the time → frame the group (not the
    # biggest face, usually the interviewer closest to the camera), also on samples where it is slightly wider
    extents, conversation, wide_conversation = _conversation(samples, half_w)
    if wide_conversation and speakers is not None and speakers.mapped:
        # the people talking do not fit together: cut to whoever speaks (voices matched to faces)
        kfs_speakers = _plan_speakers(speakers, start, end, lo_x, hi_x, lo_y, hi_y)
        if kfs_speakers:
            log.info("smart reframe planned", extra=ctx(samples=n, keyframes=len(kfs_speakers), source="speaker",
                                                       start=start, end=end))
            return ReframePlan(method=ReframeMethod.SMART, keyframes=kfs_speakers, source="faces+speaker")
    for s, ext in zip(samples, extents, strict=True):
        tx, ty = s.interest.x, s.interest.y
        if conversation and ext is not None and ext[1] - ext[0] <= 2 * half_w * GROUP_MAX_OVERFLOW:
            tx, ty = (ext[0] + ext[1]) / 2, ext[2]
        elif two_shot and len(s.face_boxes) >= 2:
            # the two faces do not fit in the crop: their midpoint is usually an empty wall between them, so
            # frame one face. The bigger one wins; on a tie, the one the interest point (motion/saliency) is nearest
            big = sorted(s.face_boxes, key=lambda b: b[2] * b[3], reverse=True)[:2]
            area_a, area_b = big[0][2] * big[0][3], big[1][2] * big[1][3]
            if area_b >= 0.95 * area_a:
                big.sort(key=lambda b: abs(_face_center(b)[0] - s.interest.x))
            tx, ty = _face_center(big[0])
        elif len(s.face_boxes) >= 2 and not any(b[0] <= tx <= b[0] + b[2] for b in s.face_boxes):
            # several people far apart and the interest point fell on the empty wall between them: frame the face
            # nearest to it instead of nothing
            tx, ty = min((_face_center(b) for b in s.face_boxes), key=lambda c: abs(c[0] - s.interest.x))
        ts.append(s.t - start)
        xs.append(min(max(tx, 0.0), 1.0))
        ys.append(min(max(ty, 0.0), 1.0))
        ws.append(max(0.05, min(1.0, s.interest.weight)))

    # the source cut to another camera in the first second: the frames before the cut are not where the action is
    lead = [i for i, t in enumerate(ts) if t <= ts[0] + 1.0]
    lead_jumps = [i for i in lead[1:] if abs(xs[i] - xs[i - 1]) > CAMERA_CUT_JUMP]
    if lead_jumps:
        for i in range(lead_jumps[-1]):
            xs[i], ys[i] = xs[lead_jumps[-1]], ys[lead_jumps[-1]]
    # robust (median) then smooth (weighted moving average) target track
    fx = moving_average(ts, median_filter(ts, xs, ws), ws)
    fy = moving_average(ts, median_filter(ts, ys, ws), ws)
    # start where the action is: weighted mean of the first second
    first = [i for i, t in enumerate(ts) if t <= ts[0] + 1.0]
    wsum = sum(ws[i] for i in first)
    x0 = sum(fx[i] * ws[i] for i in first) / wsum
    y0 = sum(fy[i] * ws[i] for i in first) / wsum
    px = simulate_camera(ts, fx, lo_x, hi_x, start_pos=x0)
    py = simulate_camera(ts, fy, lo_y, hi_y, start_pos=y0)
    kfs = path_to_keyframes(ts, px, py)

    if with_faces >= 0.3 * n:
        source = "faces"
    elif sum(s.motion for s in samples) / n >= 0.04:
        source = "motion"
    else:
        source = "saliency"
    if two_shot:
        source = f"{source}+two_shot"
    elif conversation:
        source = f"{source}+group"
    log.info("smart reframe planned", extra=ctx(samples=n, keyframes=len(kfs), source=source, start=start, end=end))
    return ReframePlan(method=ReframeMethod.SMART, keyframes=kfs, source=source)


# ----- split
def _panel_aspect(aspect: AspectRatio, ratio: float) -> float:
    aw, ah = aspect.ratio
    return (aw / ah) / ratio


def _region_with_aspect(cx: float, cy: float, panel_aspect: float, src_aspect: float,
                        max_w: float = 1.0, max_h: float = 1.0) -> SplitRegion:
    """Largest region (normalized) with the panel's pixel aspect fitting in max_w × max_h, centered at (cx, cy)."""
    # pixel aspect (w_px / h_px) = (w * W) / (h * H) = (w / h) * src_aspect
    norm_aspect = panel_aspect / src_aspect  # required w/h in normalized units
    w, h = max_w, max_w / norm_aspect
    if h > max_h:
        h, w = max_h, max_h * norm_aspect
    w, h = min(w, 1.0), min(h, 1.0)
    x = min(max(cx - w / 2, 0.0), 1.0 - w)
    y = min(max(cy - h / 2, 0.0), 1.0 - h)
    return SplitRegion(x=_q(x), y=_q(y), w=_q(w), h=_q(h))


def _plan_split(samples: list[VisualSample], aspect: AspectRatio, src_aspect: float) -> ReframePlan:
    ratio = 0.5
    face_samples = [s for s in samples if s.face_boxes]
    if not face_samples:
        return ReframePlan(
            method=ReframeMethod.SPLIT,
            split_top=SplitRegion(x=0, y=0, w=0.5, h=1),
            split_bottom=SplitRegion(x=0.5, y=0, w=0.5, h=1),
            split_ratio=ratio,
            source="halves",
        )
    # most frequent face area on a 6×6 grid (a corner webcam is persistent → dominates)
    grid = 6
    cells: Counter[tuple[int, int]] = Counter()
    boxes_by_cell: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}
    for s in face_samples:
        seen: set[tuple[int, int]] = set()
        for b in s.face_boxes:
            fx, fy = _face_center(b)
            cell = (min(grid - 1, int(fx * grid)), min(grid - 1, int(fy * grid)))
            boxes_by_cell.setdefault(cell, []).append(b)
            if cell not in seen:
                cells[cell] += 1
                seen.add(cell)
    cell, count = cells.most_common(1)[0]
    boxes = boxes_by_cell[cell]
    med = [sorted(b[i] for b in boxes)[len(boxes) // 2] for i in range(4)]
    fcx, fcy = med[0] + med[2] / 2, med[1] + med[3] / 2
    persistent = count >= 0.6 * max(1, len(samples))
    # face region: ~3.5 face heights tall (head + shoulders / whole webcam frame), panel aspect
    top_aspect = _panel_aspect(aspect, ratio)
    bottom_aspect = _panel_aspect(aspect, 1 - ratio)
    face_h = min(1.0, max(0.25, med[3] * 3.5))
    top = _region_with_aspect(fcx, fcy + med[3] * 0.4, top_aspect, src_aspect, max_w=1.0, max_h=face_h)
    # action region: motion-weighted interest centroid, excluding samples dominated by the face area
    num_x = num_y = den = 0.0
    for s in samples:
        w = max(1e-3, s.motion) * max(0.05, s.interest.weight)
        ix, iy = s.interest.x, s.interest.y
        if abs(ix - fcx) < med[2] and abs(iy - fcy) < med[3]:
            continue  # interest point on the facecam itself
        num_x += ix * w
        num_y += iy * w
        den += w
    acx, acy = (num_x / den, num_y / den) if den > 0 else (0.5, 0.5)
    bottom = _region_with_aspect(acx, acy, bottom_aspect, src_aspect)
    return ReframePlan(
        method=ReframeMethod.SPLIT,
        split_top=top,
        split_bottom=bottom,
        split_ratio=ratio,
        source="facecam" if persistent else "faces",
    )


# --------------------------------------------------------------------------- FFmpeg filters
def _num(v: float) -> str:
    """Compact exact-enough decimal for FFmpeg expressions (no exponent notation)."""
    s = f"{float(v):.9f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _center_expr(kfs: Sequence[CropKeyframe], axis: str) -> str:
    """Piecewise-linear normalized center as an expression of ``t`` (balanced if-tree, depth O(log n))."""
    vals = [k.x if axis == "x" else k.y for k in kfs]
    times = [k.t for k in kfs]
    if len(kfs) == 1 or all(abs(v - vals[0]) < 1e-12 for v in vals):
        return _num(vals[0])

    def seg(i: int) -> str:  # linear segment between keyframe i and i+1 (t in [t_i, t_{i+1}))
        t0, t1, v0, v1 = times[i], times[i + 1], vals[i], vals[i + 1]
        if t1 - t0 <= 0 or abs(v1 - v0) < 1e-12:
            return _num(v1 if t1 - t0 <= 0 else v0)
        return f"{_num(v0)}+({_num(v1 - v0)})*(t-{_num(t0)})/{_num(t1 - t0)}"

    def tree(lo: int, hi: int) -> str:  # segments lo..hi inclusive
        if lo == hi:
            return seg(lo)
        mid = (lo + hi + 1) // 2  # first segment of the right half starts at times[mid]
        return f"if(lt(t,{_num(times[mid])}),{tree(lo, mid - 1)},{tree(mid, hi)})"

    inner = tree(0, len(kfs) - 2)
    return f"if(lt(t,{_num(times[0])}),{_num(vals[0])},if(lt(t,{_num(times[-1])}),{inner},{_num(vals[-1])}))"


def _px_expr(center: str, size_src: int, size_crop: int) -> str:
    """clamp(round(c*S - s/2), 0, S-s) with JS rounding, as an FFmpeg expression."""
    if _is_number(center):
        v = min(max(js_round(float(center) * size_src - size_crop / 2), 0), size_src - size_crop)
        return str(v)
    return f"clip(floor(({center})*{size_src}-{_num(size_crop / 2)}+0.5),0,{size_src - size_crop})"


def _is_number(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


def output_aspect(out_w: int, out_h: int) -> tuple[int, int]:
    """Target ratio for an output size: snaps to a standard AspectRatio when within 1 % (preview sizes such as
    544×680 or 540×960 must crop exactly like the export)."""
    r = out_w / out_h
    for a in AspectRatio:
        aw, ah = a.ratio
        if abs(r - aw / ah) / (aw / ah) < 0.01:
            return aw, ah
    return _reduce(out_w, out_h)


def _even(v: float) -> int:
    return max(2, 2 * js_round(v / 2))


def _region_crop(region: SplitRegion, src_w: int, src_h: int, panel_w: int, panel_h: int) -> tuple[int, int, int, int]:
    """Crop (w, h, x, y) of the panel's aspect, as large as possible inside ``region``, centered on it."""
    rx, ry = region.x * src_w, region.y * src_h
    rw, rh = min(region.w * src_w, src_w - rx), min(region.h * src_h, src_h - ry)
    if rw < 2 or rh < 2 or panel_w <= 0 or panel_h <= 0:
        raise AppError(ErrorCode.VALIDATION, "Split region is outside the frame or too small", recoverable=True)
    pa = panel_w / panel_h
    if rw / rh > pa:
        ch, cw = rh, rh * pa
    else:
        cw, ch = rw, rw / pa
    icw = min(src_w, max(2, 2 * math.floor(cw / 2)))
    ich = min(src_h, max(2, 2 * math.floor(ch / 2)))
    cx, cy = rx + rw / 2, ry + rh / 2
    x = min(max(js_round(cx - icw / 2), 0), src_w - icw)
    y = min(max(js_round(cy - ich / 2), 0), src_h - ich)
    return icw, ich, x, y


def build_video_filter(plan: ReframePlan, src_w: int, src_h: int, out_w: int, out_h: int,
                       clip_duration: float) -> str:
    """Filtergraph fragment from ``[vin]`` to ``[vout]`` (``t`` = clip-relative time of the source frames)."""
    if src_w <= 0 or src_h <= 0 or out_w <= 0 or out_h <= 0:
        raise AppError(ErrorCode.VALIDATION, "Invalid frame sizes for reframing")
    if out_w % 2 or out_h % 2:
        raise AppError(ErrorCode.VALIDATION, f"Output size must be even, got {out_w}x{out_h}")
    tail = f"scale={out_w}:{out_h}:flags=lanczos,setsar=1,format=yuv420p"

    if plan.method == ReframeMethod.FIT:
        sigma_full = plan.background_blur * 0.5 * out_w / 1080  # px at output resolution
        bw, bh = _even(out_w / 4), _even(out_h / 4)  # blur at quarter resolution (fast, same look)
        blur = f",gblur=sigma={_num(max(0.5, sigma_full / 4))}" if plan.background_blur > 0 else ""
        return (
            f"[vin]split=2[fitbg0][fitfg0];"
            f"[fitbg0]scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={bw}:{bh}{blur},eq=brightness=-0.08:saturation=1.1,"
            f"scale={out_w}:{out_h}:flags=bicubic,setsar=1[fitbg];"
            f"[fitfg0]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:force_divisible_by=2"
            f":flags=lanczos,setsar=1[fitfg];"
            f"[fitbg][fitfg]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1,format=yuv420p[vout]"
        )

    if plan.method == ReframeMethod.SPLIT:
        top_r = plan.split_top or SplitRegion(x=0, y=0, w=0.5, h=1)
        bot_r = plan.split_bottom or SplitRegion(x=0.5, y=0, w=0.5, h=1)
        top_h = min(out_h - 2, max(2, _even(out_h * plan.split_ratio)))
        bot_h = out_h - top_h
        tw, th, tx, ty = _region_crop(top_r, src_w, src_h, out_w, top_h)
        bw, bh, bx, by = _region_crop(bot_r, src_w, src_h, out_w, bot_h)
        return (
            f"[vin]split=2[spt0][spb0];"
            f"[spt0]crop={tw}:{th}:{tx}:{ty},scale={out_w}:{top_h}:flags=lanczos,setsar=1[spt];"
            f"[spb0]crop={bw}:{bh}:{bx}:{by},scale={out_w}:{bot_h}:flags=lanczos,setsar=1[spb];"
            f"[spt][spb]vstack=inputs=2,setsar=1,format=yuv420p[vout]"
        )

    aw, ah = output_aspect(out_w, out_h)
    cw, ch = crop_size_for_ratio(src_w, src_h, aw, ah, plan.zoom)
    kfs = _effective_keyframes(plan)
    # keyframes past the clip end never show: keep one beyond the end so interpolation stays exact
    kfs = _trim_keyframes(kfs, clip_duration)
    xe = _px_expr(_center_expr(kfs, "x"), src_w, cw)
    ye = _px_expr(_center_expr(kfs, "y"), src_h, ch)
    xq = xe if _is_number(xe) else f"'{xe}'"
    yq = ye if _is_number(ye) else f"'{ye}'"
    return f"[vin]crop=w={cw}:h={ch}:x={xq}:y={yq}:exact=1,{tail}[vout]"


def _trim_keyframes(kfs: list[CropKeyframe], clip_duration: float) -> list[CropKeyframe]:
    if clip_duration <= 0 or len(kfs) <= 1:
        return kfs
    out: list[CropKeyframe] = []
    for k in kfs:
        out.append(k)
        if k.t >= clip_duration:
            break
    return out
