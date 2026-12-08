"""Punch-in zooms on the output frame (ARCHITECTURE §16.3), mirrored by ``frontend/src/lib/zoom.ts``.

::

    smoothstep(u) = u²(3 - 2u), u clamped to [0, 1]
    E = min(ease, (end - start) / 2)
    e_k(t) = 0 outside [start, end]; smoothstep((t - start) / E) on [start, start + E);
             smoothstep((end - t) / E) on (end - E, end]; 1 in between (E = 0 → 1 on the whole interval)
    z(t) = 1 + max_k (scale_k - 1)·e_k(t)
    center: the event with the largest (scale - 1)·e_k(t) > 0 (ties → first in list order); none → (0.5, 0.5)
    zoom_punch transitions (§16.4) multiply: p(t) = 1 + 0.15·(1 - smoothstep((t - c) / d)) on [c, c + d]
    Z = z(t)·Π p(t);  visible window of the W×H frame: w = W/Z, h = H/Z, corner (x·W·(1 - 1/Z), y·H·(1 - 1/Z))

FFmpeg: the window is applied with the ``perspective`` filter (``sense=source``, ``eval=frame``): its four
source corners are the window corners, so the window is resampled with sub-pixel precision (bicubic) — no integer
crop/scale rounding, hence no jitter. ``perspective`` has no time variable; its ``in`` variable is the 1-based
input frame number, so the filter must run on a constant frame rate stream starting at t=0 and ``t = (in-1)/fps``.
The filter is only enabled inside zoom/punch windows (identity elsewhere, zero cost).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

PUNCH_SCALE = 1.15  # zoom_punch transition: extra zoom at the cut, eased back to 1


class ZoomLike(Protocol):
    @property
    def start(self) -> float: ...

    @property
    def end(self) -> float: ...

    @property
    def scale(self) -> float: ...

    @property
    def x(self) -> float: ...

    @property
    def y(self) -> float: ...

    @property
    def ease(self) -> float: ...


@dataclass(frozen=True)
class ZoomState:
    z: float  # total zoom factor (≥ 1)
    x: float  # normalized center
    y: float


@dataclass(frozen=True)
class Window:
    x: float  # top-left corner in output pixels
    y: float
    w: float
    h: float


def smoothstep(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


def effective_ease(z: ZoomLike) -> float:
    return max(0.0, min(z.ease, (z.end - z.start) / 2))


def envelope(t: float, z: ZoomLike) -> float:
    if t < z.start or t > z.end:
        return 0.0
    e = effective_ease(z)
    if e <= 0:
        return 1.0
    if t < z.start + e:
        return smoothstep((t - z.start) / e)
    if t > z.end - e:
        return smoothstep((z.end - t) / e)
    return 1.0


def punch_factor(t: float, punches: Sequence[tuple[float, float]]) -> float:
    """Product of the zoom_punch factors active at ``t``; ``punches`` = (cut time, duration)."""
    f = 1.0
    for c, d in punches:
        if d > 0 and c <= t <= c + d:
            f *= 1 + (PUNCH_SCALE - 1) * (1 - smoothstep((t - c) / d))
    return f


def zoom_at(t: float, zooms: Sequence[ZoomLike], punches: Sequence[tuple[float, float]] = ()) -> ZoomState:
    best_v = 0.0
    cx, cy = 0.5, 0.5
    for z in zooms:
        v = (z.scale - 1) * envelope(t, z)
        if v > best_v:
            best_v, cx, cy = v, z.x, z.y
    return ZoomState(z=(1 + best_v) * punch_factor(t, punches), x=cx, y=cy)


def visible_window(t: float, zooms: Sequence[ZoomLike], width: int, height: int,
                   punches: Sequence[tuple[float, float]] = ()) -> Window:
    s = zoom_at(t, zooms, punches)
    k = 1 - 1 / s.z
    return Window(x=s.x * width * k, y=s.y * height * k, w=width / s.z, h=height / s.z)


# --------------------------------------------------------------------------- FFmpeg
def _n(v: float) -> str:
    s = f"{float(v):.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _ss(u: str) -> str:
    # ``a;b`` evaluates a then b (sequenced), unlike the operands of ``*`` whose order C leaves unspecified
    return f"(st(1,{u});ld(1)*ld(1)*(3-2*ld(1)))"


def _env_expr(z: ZoomLike, tv: str) -> str:
    s, e, ease = z.start, z.end, effective_ease(z)
    if ease <= 0:
        return f"between({tv},{_n(s)},{_n(e)})"
    rise = _ss(f"({tv}-{_n(s)})/{_n(ease)}")
    fall = _ss(f"({_n(e)}-{tv})/{_n(ease)}")
    return (f"if(between({tv},{_n(s)},{_n(e)}),if(lt({tv},{_n(s + ease)}),{rise},"
            f"if(gt({tv},{_n(e - ease)}),{fall},1)),0)")


def _clusters(zooms: Sequence[ZoomLike]) -> list[list[int]]:
    """Indices of zooms grouped by overlapping time intervals (sorted by start)."""
    order = sorted(range(len(zooms)), key=lambda i: (zooms[i].start, i))
    groups: list[list[int]] = []
    end = -1.0
    for i in order:
        if groups and zooms[i].start <= end:
            groups[-1].append(i)
            end = max(end, zooms[i].end)
        else:
            groups.append([i])
            end = zooms[i].end
    return groups


def _zoom_exprs(zooms: Sequence[ZoomLike], tv: str) -> tuple[str, str, str]:
    """(V, X, Y): FFmpeg expressions of max_k (scale_k - 1)·e_k and the matching center."""
    if not zooms:
        return "0", "0.5", "0.5"
    pieces: list[tuple[float, float, str, str, str]] = []
    for group in _clusters(zooms):
        idx = sorted(group)  # list order decides ties
        vs = [f"({_n(zooms[i].scale - 1)}*{_env_expr(zooms[i], tv)})" for i in idx]
        if len(idx) == 1:
            v, x, y = vs[0], _n(zooms[idx[0]].x), _n(zooms[idx[0]].y)
            x = f"if(gt({v},0),{x},0.5)"
            y = f"if(gt({v},0),{y},0.5)"
        else:
            v = vs[-1]
            for item in reversed(vs[:-1]):
                v = f"max({item},{v})"
            # first event (list order) whose value equals the max and is > 0 defines the center
            x, y = "0.5", "0.5"
            for i, vi in reversed(list(zip(idx, vs, strict=True))):
                cond = f"gt({vi},0)*gte({vi},{v})"
                x = f"if({cond},{_n(zooms[i].x)},{x})"
                y = f"if({cond},{_n(zooms[i].y)},{y})"
        a = min(zooms[i].start for i in group)
        b = max(zooms[i].end for i in group)
        pieces.append((a, b, v, x, y))
    v_expr, x_expr, y_expr = "0", "0.5", "0.5"
    for a, b, v, x, y in reversed(pieces):
        cond = f"between({tv},{_n(a)},{_n(b)})"
        v_expr = f"if({cond},{v},{v_expr})"
        x_expr = f"if({cond},{x},{x_expr})"
        y_expr = f"if({cond},{y},{y_expr})"
    return v_expr, x_expr, y_expr


def _punch_expr(punches: Sequence[tuple[float, float]], tv: str) -> str:
    terms = []
    for c, d in punches:
        if d <= 0:
            continue
        ss = _ss(f"({tv}-{_n(c)})/{_n(d)}")
        terms.append(f"if(between({tv},{_n(c)},{_n(c + d)}),1+{_n(PUNCH_SCALE - 1)}*(1-{ss}),1)")
    return "*".join(terms) if terms else "1"


def active_windows(zooms: Sequence[ZoomLike], punches: Sequence[tuple[float, float]] = ()) -> list[tuple[float, float]]:
    """Merged output-time intervals where the zoom differs from 1."""
    iv = sorted([(z.start, z.end) for z in zooms if z.scale > 1 and z.end > z.start]
                + [(c, c + d) for c, d in punches if d > 0])
    out: list[tuple[float, float]] = []
    for a, b in iv:
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def build_zoom_filter(zooms: Sequence[ZoomLike], fps: float,
                      punches: Sequence[tuple[float, float]] = ()) -> str | None:
    """``perspective`` filter applying the zoom window, or None when nothing zooms.

    The input must be a constant-frame-rate stream at ``fps`` whose first frame is t=0 (the zoom is evaluated at
    ``t = (in-1)/fps``). Expressions use W/H of the stream, so the same filter works for previews and exports."""
    zs = [z for z in zooms if z.scale > 1 and z.end > z.start]
    pz = [(c, d) for c, d in punches if d > 0]
    windows = active_windows(zs, pz)
    if not windows:
        return None
    tv = f"((in-1)/{_n(fps)})"
    v, x, y = _zoom_exprs(zs, tv)
    # register 0 = total zoom Z, 2 = center (st/ld registers are per expression: each corner recomputes them)
    zexpr = f"st(0,(1+{v})*({_punch_expr(pz, tv)}))"
    left = f"{zexpr};st(2,{x});ld(2)*W*(1-1/ld(0))"
    top = f"{zexpr};st(2,{y});ld(2)*H*(1-1/ld(0))"
    right = f"{zexpr};st(2,{x});ld(2)*W*(1-1/ld(0))+W/ld(0)"
    bottom = f"{zexpr};st(2,{y});ld(2)*H*(1-1/ld(0))+H/ld(0)"
    enable = "+".join(f"between(t,{_n(a)},{_n(b)})" for a, b in windows)
    return (f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}':x2='{left}':y2='{bottom}'"
            f":x3='{right}':y3='{bottom}':interpolation=cubic:sense=source:eval=frame:enable='{enable}'")
