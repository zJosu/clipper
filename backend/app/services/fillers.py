"""Filler videos for the split-screen format (``FillerSpec``): the clip on one half, a muted looping video on the other.

Sources:

* ``builtin``: "satisfying" loops generated on this Mac the first time they are used (no third-party footage, no
  rights to worry about): bouncing balls in a ring leaving colour trails, the classic single ball that grows at
  every bounce, and "escape the ring" (balls bouncing inside a spinning ring with a small gap). 60 s at 30 fps, 1080×1080, cached under ``data/fillers/``.
* ``asset``: a video uploaded in Templates → assets (``Asset.kind == "video"``).
* ``project``: the imported media of another project, e.g. a gameplay video the user already imported.

The renderer only needs a file path (``resolve``); the editor plays the same file through
``GET /api/media/fillers/{kind}/{ref}``.
"""

from __future__ import annotations

import colorsys
import logging
import math
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sqlmodel import Session, col, select

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.paths import data_dir
from app.logging_setup import ctx
from app.models.tables import Asset, Project
from app.schemas.composition import FillerOption, FillerSpec

log = logging.getLogger(__name__)

FILLER_VERSION = 1
SIZE = 1080
FPS = 30
DURATION_S = 60


@dataclass(frozen=True)
class Builtin:
    name: str
    label: str
    seed: int


BUILTINS: dict[str, Builtin] = {
    "balls": Builtin("balls", "Bouncing balls (satisfying)", 7),
    "growing_ball": Builtin("growing_ball", "Growing ball (satisfying)", 11),
    "escape": Builtin("escape", "Escape the ring (satisfying)", 5),
}

_locks: dict[str, threading.Lock] = {name: threading.Lock() for name in BUILTINS}


def fillers_root() -> Path:
    root = data_dir() / "fillers"
    root.mkdir(parents=True, exist_ok=True)
    return root


def builtin_path(name: str) -> Path:
    return fillers_root() / f"{name}_v{FILLER_VERSION}.mp4"


# --------------------------------------------------------------------------- procedural "satisfying" loops
def _hue(h: float, s: float = 0.85, v: float = 1.0) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return int(b * 255), int(g * 255), int(r * 255)  # OpenCV draws BGR


def _frames_balls(seed: int) -> Callable[[int], np.ndarray]:
    """Balls under gravity bouncing inside a ring, leaving fading rainbow trails."""
    import cv2

    rng = np.random.default_rng(seed)
    n = 9
    center = np.array([SIZE / 2, SIZE / 2])
    ring = SIZE * 0.44
    radius = rng.uniform(26, 40, n)
    ang = rng.uniform(0, 2 * math.pi, n)
    dist = rng.uniform(0, ring * 0.5, n)
    pos = center + np.stack([np.cos(ang) * dist, np.sin(ang) * dist], axis=1)
    vel = rng.normal(0, 420, (n, 2))
    hues = np.linspace(0, 1, n, endpoint=False)
    gravity = np.array([0.0, 600.0])
    trail = np.zeros((SIZE, SIZE, 3), np.float32)
    dt = 1.0 / FPS
    sub = 4

    def frame(i: int) -> np.ndarray:
        nonlocal pos, vel, trail
        for _ in range(sub):
            h = dt / sub
            vel += gravity * h
            pos += vel * h
            rel = pos - center
            d = np.linalg.norm(rel, axis=1)
            hit = d + radius > ring
            if hit.any():
                nrm = rel[hit] / d[hit, None]
                vn = (vel[hit] * nrm).sum(axis=1, keepdims=True)
                vel[hit] = vel[hit] - 2 * vn * nrm * (vn > 0)
                vel[hit] *= 1.004  # keep the energy up: the show never settles
                pos[hit] = center + nrm * (ring - radius[hit, None])
            speed = np.linalg.norm(vel, axis=1)
            fast = speed > 1500
            vel[fast] *= (1500 / speed[fast])[:, None]
        trail *= 0.90
        img = np.zeros((SIZE, SIZE, 3), np.uint8)
        layer = np.zeros_like(img)
        for k in range(n):
            color = _hue(hues[k] + i / (FPS * 12))
            cv2.circle(layer, (int(pos[k, 0]), int(pos[k, 1])), int(radius[k]), color, -1, cv2.LINE_AA)
        trail = np.maximum(trail, layer.astype(np.float32) * 0.55)
        img[:] = trail.astype(np.uint8)
        cv2.circle(img, (SIZE // 2, SIZE // 2), int(ring), (235, 235, 235), 6, cv2.LINE_AA)
        img = np.maximum(img, layer)
        return img

    return frame


def _frames_growing_ball(seed: int) -> Callable[[int], np.ndarray]:
    """One ball bouncing inside a ring that grows a little at every bounce, drawing a line to each contact point;
    when it fills the ring it resets (several cycles per minute)."""
    import cv2

    rng = np.random.default_rng(seed)
    center = np.array([SIZE / 2, SIZE / 2])
    ring = SIZE * 0.44
    gravity = np.array([0.0, 700.0])
    state = {"r": 22.0, "pos": center + np.array([60.0, -120.0]), "vel": np.array([240.0, 0.0]), "hue": 0.0}
    contacts: list[tuple[int, int, tuple[int, int, int]]] = []
    dt = 1.0 / FPS
    sub = 6

    def reset() -> None:
        state["r"] = 22.0
        state["pos"] = center + rng.uniform(-80, 80, 2)
        state["vel"] = rng.normal(0, 260, 2)
        contacts.clear()

    def frame(i: int) -> np.ndarray:
        for _ in range(sub):
            h = dt / sub
            vel, pos, r = state["vel"], state["pos"], state["r"]
            vel = vel + gravity * h
            pos = pos + vel * h
            rel = pos - center
            d = float(np.linalg.norm(rel))
            if d + r > ring:
                nrm = rel / d
                vn = float(vel @ nrm)
                if vn > 0:
                    vel = vel - 2 * vn * nrm
                    vel *= 1.025
                pos = center + nrm * (ring - r)
                r += 7.0
                state["hue"] = float(state["hue"]) + 0.045
                cp = center + nrm * ring
                contacts.append((int(cp[0]), int(cp[1]), _hue(float(state["hue"]))))
                if r > ring * 0.93:
                    state["vel"], state["pos"], state["r"] = vel, pos, r
                    reset()
                    break
            speed = float(np.linalg.norm(vel))
            if speed > 1300:
                vel *= 1300 / speed
            state["vel"], state["pos"], state["r"] = vel, pos, r
        img = np.full((SIZE, SIZE, 3), 12, np.uint8)
        bx, by = int(state["pos"][0]), int(state["pos"][1])
        for x, y, c in contacts[-160:]:
            cv2.line(img, (x, y), (bx, by), c, 2, cv2.LINE_AA)
        cv2.circle(img, (SIZE // 2, SIZE // 2), int(ring), (235, 235, 235), 6, cv2.LINE_AA)
        cv2.circle(img, (bx, by), int(state["r"]), _hue(float(state["hue"])), -1, cv2.LINE_AA)
        cv2.circle(img, (bx, by), int(state["r"]), (255, 255, 255), 3, cv2.LINE_AA)
        return img

    return frame


def _frames_escape(seed: int) -> Callable[[int], np.ndarray]:
    """"Escape the ring": a spinning ring with a small gap; balls bounce inside and only rarely slip out. Every
    escaped ball falls away and two new ones appear in the centre (capped), with a live counter."""
    import cv2

    rng = np.random.default_rng(seed)
    center = np.array([SIZE / 2, SIZE / 2 + 30])
    ring = SIZE * 0.40
    gap = 0.42  # radians
    spin = 0.9  # radians per second
    gravity = np.array([0.0, 520.0])
    r_ball = 20.0
    max_inside = 24
    balls: list[dict[str, object]] = []
    escaped_total = [0]

    def spawn() -> None:
        ang = rng.uniform(0, 2 * math.pi)
        balls.append({"pos": center + rng.uniform(-30, 30, 2), "vel": np.array([math.cos(ang), math.sin(ang)]) * 380,
                      "hue": float(rng.uniform(0, 1)), "out": False, "trail": []})

    spawn()
    dt = 1.0 / FPS
    sub = 6

    def frame(i: int) -> np.ndarray:
        t0 = i * dt
        for k in range(sub):
            h = dt / sub
            rot = (t0 + k * h) * spin
            new = 0
            for b in balls:
                vel = b["vel"] + gravity * h  # type: ignore[operator]
                pos = b["pos"] + vel * h
                if not b["out"]:
                    rel = pos - center
                    d = float(np.linalg.norm(rel))
                    if d + r_ball > ring:
                        ang = (math.atan2(rel[1], rel[0]) - rot) % (2 * math.pi)
                        if ang < gap:  # through the gap
                            b["out"] = True
                            escaped_total[0] += 1
                            new += 2
                        else:
                            nrm = rel / d
                            vn = float(vel @ nrm)
                            if vn > 0:
                                vel = (vel - 2 * vn * nrm) * 1.01
                            pos = center + nrm * (ring - r_ball)
                speed = float(np.linalg.norm(vel))
                if speed > 1100:
                    vel = vel * (1100 / speed)
                b["vel"], b["pos"] = vel, pos
            inside = sum(1 for b in balls if not b["out"])
            for _ in range(min(new, max(0, max_inside - inside))):
                spawn()
            balls[:] = [b for b in balls if float(b["pos"][1]) < SIZE + 60]  # type: ignore[index]
            if not any(not b["out"] for b in balls):
                spawn()
        img = np.full((SIZE, SIZE, 3), 14, np.uint8)
        rot_deg = math.degrees((t0 * spin) % (2 * math.pi))
        cv2.ellipse(img, (int(center[0]), int(center[1])), (int(ring), int(ring)), rot_deg,
                    math.degrees(gap), 360, (240, 240, 240), 8, cv2.LINE_AA)
        inside = sum(1 for b in balls if not b["out"])
        label = f"BALLS: {inside}   ESCAPED: {escaped_total[0]}"
        (tw, _), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_DUPLEX, 1.2, 3)
        cv2.putText(img, label, ((SIZE - tw) // 2, int(center[1] - ring * 0.6)), cv2.FONT_HERSHEY_DUPLEX, 1.2,
                    (150, 150, 150), 3, cv2.LINE_AA)
        for b in balls:
            trail = b["trail"]
            assert isinstance(trail, list)
            trail.append((int(b["pos"][0]), int(b["pos"][1])))  # type: ignore[index]
            del trail[:-8]
            color = _hue(float(b["hue"]) + i / (FPS * 20))  # type: ignore[arg-type]
            for j, (x, y) in enumerate(trail[:-1]):
                fade = (j + 1) / len(trail)
                cv2.circle(img, (x, y), int(r_ball * fade), tuple(int(c * fade * 0.6) for c in color), -1, cv2.LINE_AA)
            x, y = trail[-1]
            cv2.circle(img, (x, y), int(r_ball), color, -1, cv2.LINE_AA)
        return img

    return frame


_GENERATORS: dict[str, Callable[[int], Callable[[int], np.ndarray]]] = {
    "escape": _frames_escape,
    "balls": _frames_balls,
    "growing_ball": _frames_growing_ball,
}


def generate_builtin(name: str, dest: Path) -> Path:
    """Render a built-in loop to ``dest`` (raw BGR frames piped into FFmpeg; ~20-40 s on an M-series Mac)."""
    b = BUILTINS[name]
    frame = _GENERATORS[name](b.seed)
    tmp = dest.with_name(f".{dest.stem}.partial.mp4")
    cmd = [get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{SIZE}x{SIZE}", "-r", str(FPS), "-i", "-",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", "-an", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for i in range(FPS * DURATION_S):
            proc.stdin.write(frame(i).tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        if proc.wait() != 0:
            raise AppError(ErrorCode.FFMPEG_FAILED, f"Could not generate the '{name}' filler: {err[-300:]}")
    except BaseException:
        proc.kill()
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    log.info("filler generated", extra=ctx(name=name, path=str(dest)))
    return dest


def ensure_builtin(name: str) -> Path:
    if name not in BUILTINS:
        raise AppError(ErrorCode.NOT_FOUND, f"Unknown built-in filler '{name}'")
    path = builtin_path(name)
    if path.is_file():
        return path
    with _locks[name]:  # one generation at a time per loop (preview + export may ask together)
        if not path.is_file():
            generate_builtin(name, path)
    return path


# --------------------------------------------------------------------------- resolution and listing
def resolve(spec: FillerSpec, session: Session) -> Path:
    """File of a filler (generating a built-in loop on first use). ``NOT_FOUND`` when it no longer exists."""
    if spec.kind == "builtin":
        return ensure_builtin(spec.ref)
    if spec.kind == "asset":
        asset = session.get(Asset, spec.ref)
        if asset is None or asset.kind != "video" or not Path(asset.path).is_file():
            raise AppError(ErrorCode.NOT_FOUND, "The filler video was deleted; choose another one in Framing")
        return Path(asset.path)
    project = session.get(Project, spec.ref)
    if project is None or not project.media_path or not Path(project.media_path).is_file():
        raise AppError(ErrorCode.NOT_FOUND, "The project used as filler has no imported video any more")
    return Path(project.media_path)


def validate(spec: FillerSpec, session: Session) -> None:
    """``NOT_FOUND`` when the filler does not exist (built-in loops are not generated here)."""
    if spec.kind == "builtin":
        if spec.ref not in BUILTINS:
            raise AppError(ErrorCode.NOT_FOUND, f"Unknown built-in filler '{spec.ref}'")
        return
    resolve(spec, session)


def filler_duration(spec: FillerSpec, session: Session | None = None) -> float | None:
    """Length of a filler in seconds from what is already known (no probing): fixed for built-in loops, the stored
    duration of the asset or project otherwise (``None`` when unknown or without a session)."""
    if spec.kind == "builtin":
        return float(DURATION_S)
    if session is None:
        return None
    row: Asset | Project | None = (session.get(Asset, spec.ref) if spec.kind == "asset"
                                   else session.get(Project, spec.ref))
    return row.duration if row is not None else None


def wrapped_offset(offset: float, duration: float | None) -> float:
    """``offset`` folded into the filler's length (seeking past the end of a looped input yields nothing)."""
    if not duration or duration <= 1.0:
        return 0.0
    return round(offset % duration, 3)


def media_url(kind: str, ref: str) -> str:
    return f"/api/media/fillers/{kind}/{ref}"


def list_options(session: Session, exclude_project: str | None = None) -> list[FillerOption]:
    """Built-in loops, uploaded videos and projects with imported media (newest first)."""
    out: list[FillerOption] = []
    for b in BUILTINS.values():
        path = builtin_path(b.name)
        out.append(FillerOption(kind="builtin", ref=b.name, label=b.label,
                                duration=float(DURATION_S) if path.is_file() else None,
                                media_url=media_url("builtin", b.name)))
    assets = session.exec(select(Asset).where(Asset.kind == "video").order_by(col(Asset.created_at).desc())).all()
    for a in assets:
        if Path(a.path).is_file():
            out.append(FillerOption(kind="asset", ref=a.id, label=a.filename, duration=a.duration,
                                    media_url=media_url("asset", a.id)))
    projects = session.exec(select(Project).order_by(col(Project.created_at).desc())).all()
    for p in projects:
        if p.id == exclude_project or not p.media_path or not Path(p.media_path).is_file():
            continue
        out.append(FillerOption(kind="project", ref=p.id, label=p.title, duration=p.duration,
                                media_url=media_url("project", p.id)))
    return out
