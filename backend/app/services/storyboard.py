"""Storyboards for the optional source-range picker (ARCHITECTURE §16.7): small thumbnails along the ORIGINAL video
timeline + chapters, without downloading the video.

* YouTube (and any extractor exposing ``format_note == "storyboard"`` formats): the sprite sheets yt-dlp lists
  (``rows`` × ``columns`` tiles per fragment) are downloaded and sliced with OpenCV into ≤ 160 px JPEGs.
  Other URLs without storyboard formats → ``frames == []`` (chapters only).
* Local uploads: FFmpeg input-seeks ``count`` frames at 160 px wide (≤ 2 FFmpeg processes in parallel).
* Chapters: yt-dlp ``chapters``; else ``"00:00 Title"`` timestamp lists parsed from the description (URLs);
  container chapters via ffprobe (local files).

Results are cached under ``cache/<media_key>/storyboard/`` (manifest ``n<count>.json`` + JPEGs) and served by
``GET /api/media/storyboards/{key}/{file}``. Synchronous: call through ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.paths import atomic_write_text, data_dir, is_within
from app.core.proc import CancelToken, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.common import SourceType
from app.schemas.composition import Chapter, Storyboard, StoryboardFrame

log = logging.getLogger(__name__)

STORYBOARD_VERSION = 1
FRAME_WIDTH = 160
JPEG_QUALITY = 82
SHEET_MAX_BYTES = 5 * 1024 * 1024
_SB_DIR = "storyboard"
_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}\.jpg$")
# YouTube's real tile interval (ms, in the player spec) is not exposed by yt-dlp, which reports
# fps = frame_count / duration. The interval is a round value; snap to it when the estimate is within 3 %.
_NICE_INTERVALS = (0.5, 1.0, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 20.0, 30.0, 60.0)


# --------------------------------------------------------------------------- paths / cache
def storyboard_dir(media_key: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", media_key)
    return data_dir() / "cache" / safe / _SB_DIR


def frame_url(media_key: str, file: str) -> str:
    return f"/api/media/storyboards/{media_key}/{file}"


def resolve_frame_file(key: str, file: str) -> Path | None:
    """Path of a served storyboard JPEG, or ``None`` when the names are unsafe or the file does not exist."""
    if not _KEY_RE.match(key) or not _FILE_RE.match(file) or key in (".", ".."):
        return None
    path = storyboard_dir(key) / file
    root = data_dir() / "cache"
    if not is_within(path, root) or not path.is_file():
        return None
    return path


def _manifest_path(media_key: str, count: int) -> Path:
    return storyboard_dir(media_key) / f"n{count}.json"


def _load_cached(media_key: str, count: int) -> Storyboard | None:
    path = _manifest_path(media_key, count)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != STORYBOARD_VERSION:
        return None
    try:
        sb = Storyboard.model_validate(raw.get("storyboard"))
    except ValueError:
        return None
    d = storyboard_dir(media_key)
    if any(not (d / f.url.rsplit("/", 1)[-1]).is_file() for f in sb.frames):
        return None
    return sb


def _save(media_key: str, count: int, sb: Storyboard) -> None:
    atomic_write_text(_manifest_path(media_key, count),
                      json.dumps({"version": STORYBOARD_VERSION, "storyboard": sb.model_dump(mode="json")}))


# --------------------------------------------------------------------------- chapters
_TS = r"(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,2}):(?P<s>\d{2})"
_LEAD_RE = re.compile(rf"^\W{{0,3}}[\[(]?{_TS}[\])]?\s*(?:[-–—:|.)\]]\s*)?(?P<title>.*\S.*)$")
_TRAIL_RE = re.compile(rf"^(?P<title>.*?\S)\s*(?:[-–—:|(\[]\s*)?[\[(]?{_TS}[\])]?\s*$")


def _ts_seconds(h: str | None, m: str, s: str) -> float | None:
    mm, ss = int(m), int(s)
    if ss >= 60 or (h is not None and mm >= 60):
        return None
    return (int(h) * 3600 if h else 0) + mm * 60 + ss


def _clean_title(title: str) -> str:
    title = re.sub(r"^[\s\-–—:|•*·.)\]]+", "", title)
    title = re.sub(r"[\s\-–—:|•*·(\[]+$", "", title)
    return re.sub(r"\s+", " ", title).strip()[:120]


def chapters_from_description(description: str | None, duration: float | None,
                              min_entries: int = 3) -> list[Chapter]:
    """Parse a YouTube-style chapter list (``00:00 Intro`` / ``Intro - 1:02:03`` one per line).

    Entries must be strictly ascending and inside the video; fewer than ``min_entries`` → no chapters (a lone
    timestamp in a sentence is not a chapter list)."""
    if not description:
        return []
    entries: list[tuple[float, str]] = []
    for line in description.splitlines():
        line = line.strip()
        if not line or len(line) > 200:
            continue
        m = _LEAD_RE.match(line) or _TRAIL_RE.match(line)
        if not m:
            continue
        t = _ts_seconds(m.group("h"), m.group("m"), m.group("s"))
        if t is None or (duration and t >= duration):
            continue
        if entries and t <= entries[-1][0]:
            continue
        entries.append((float(t), _clean_title(m.group("title"))))
    if len(entries) < min_entries:
        return []
    out: list[Chapter] = []
    for i, (t, title) in enumerate(entries):
        end = entries[i + 1][0] if i + 1 < len(entries) else float(duration or t)
        if end <= t:
            continue
        out.append(Chapter(title=title or f"Chapter {i + 1}", start=t, end=end))
    return out


def chapters_from_info(info: dict[str, Any], duration: float | None) -> list[Chapter]:
    """yt-dlp ``chapters`` (sanitised) or, when absent, chapters parsed from the description."""
    out: list[Chapter] = []
    raw = info.get("chapters") or []
    for i, ch in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(ch, dict):
            continue
        try:
            start = float(ch.get("start_time") or 0.0)
            end = float(ch.get("end_time") or (duration or 0.0))
        except (TypeError, ValueError):
            continue
        if duration:
            end = min(end, float(duration))
        if end > start:
            out.append(Chapter(title=str(ch.get("title") or f"Chapter {i + 1}").strip()[:120] or f"Chapter {i + 1}",
                               start=start, end=end))
    if out:
        return out
    return chapters_from_description(info.get("description"), duration)


def chapters_from_file(path: Path, duration: float | None, token: CancelToken | None = None) -> list[Chapter]:
    """Container chapters (MP4/MKV/MOV) via ffprobe; ``[]`` when there are none or ffprobe fails."""
    binary = get_settings().ffprobe_bin
    try:
        res = run_command([binary, "-v", "error", "-of", "json", "-show_chapters", str(path)], token=token,
                          timeout=60)
        data = json.loads(res.stdout or "{}") if res.returncode == 0 else {}
    except (OSError, json.JSONDecodeError):
        return []
    out: list[Chapter] = []
    for i, ch in enumerate(data.get("chapters") or []):
        try:
            start, end = float(ch.get("start_time")), float(ch.get("end_time"))
        except (TypeError, ValueError):
            continue
        if duration:
            end = min(end, float(duration))
        if end > start:
            title = str((ch.get("tags") or {}).get("title") or f"Chapter {i + 1}").strip()[:120]
            out.append(Chapter(title=title or f"Chapter {i + 1}", start=start, end=end))
    return out


# --------------------------------------------------------------------------- YouTube storyboards
def storyboard_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for f in info.get("formats") or []:
        if not isinstance(f, dict) or f.get("format_note") != "storyboard":
            continue
        if f.get("rows") and f.get("columns") and f.get("width") and f.get("height") and f.get("fragments"):
            out.append(f)
    return out


def pick_storyboard_format(formats: Sequence[dict[str, Any]], target_width: int = FRAME_WIDTH) -> dict[str, Any] | None:
    """Smallest tiles at least ~``target_width`` wide (fewest bytes for a sharp thumbnail); else the largest."""
    if not formats:
        return None
    big = [f for f in formats if int(f["width"]) >= target_width * 0.9]
    if big:
        return min(big, key=lambda f: (int(f["width"]), -len(f["fragments"])))
    return max(formats, key=lambda f: int(f["width"]))


def tile_interval(frame_count: int, duration: float) -> float:
    """Seconds between storyboard tiles (estimate snapped to YouTube's round intervals)."""
    est = duration / max(1, frame_count)
    for nice in _NICE_INTERVALS:
        if abs(est - nice) <= nice * 0.03:
            return nice
    return est


def storyboard_tiles(fmt: dict[str, Any], duration: float) -> list[tuple[int, int, float]]:
    """``(fragment index, tile index in the sheet, original time)`` of every tile of a storyboard format."""
    rows, cols = int(fmt["rows"]), int(fmt["columns"])
    per_sheet = rows * cols
    fps = float(fmt.get("fps") or 0.0)
    frags = fmt["fragments"]
    frame_count = round(fps * duration) if fps > 0 else per_sheet * len(frags)
    frame_count = max(1, min(frame_count, per_sheet * len(frags)))
    interval = tile_interval(frame_count, duration)
    out: list[tuple[int, int, float]] = []
    for k in range(frame_count):
        t = k * interval
        if t >= duration:
            break
        out.append((k // per_sheet, k % per_sheet, round(t, 3)))
    return out


def select_evenly(n_available: int, count: int) -> list[int]:
    """``min(count, n_available)`` indices spread evenly over ``range(n_available)`` (first and last included)."""
    if n_available <= 0:
        return []
    if count >= n_available:
        return list(range(n_available))
    if count == 1:
        return [0]
    return sorted({round(i * (n_available - 1) / (count - 1)) for i in range(count)})


def _download_sheet(client: httpx.Client, url: str, headers: dict[str, str]) -> bytes:
    with client.stream("GET", url, headers=headers) as resp:
        if resp.status_code != 200:
            raise AppError(ErrorCode.DOWNLOAD_FAILED, f"Storyboard sheet unavailable (HTTP {resp.status_code})",
                           recoverable=True)
        buf = bytearray()
        for chunk in resp.iter_bytes(65536):
            buf.extend(chunk)
            if len(buf) > SHEET_MAX_BYTES:
                raise AppError(ErrorCode.DOWNLOAD_FAILED, "Storyboard sheet too large", recoverable=True)
    return bytes(buf)


def _write_jpeg(img: Any, out: Path) -> None:
    import cv2

    h, w = img.shape[:2]
    if w > FRAME_WIDTH:
        nh = max(2, round(h * FRAME_WIDTH / w))
        img = cv2.resize(img, (FRAME_WIDTH, nh), interpolation=cv2.INTER_AREA)
    ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
    if not ok:
        raise AppError(ErrorCode.INTERNAL, "Could not encode a storyboard frame")
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes(enc.tobytes())
    tmp.replace(out)


def youtube_storyboard_frames(info: dict[str, Any], media_key: str, count: int, duration: float,
                              token: CancelToken | None = None,
                              client: httpx.Client | None = None) -> list[StoryboardFrame]:
    """Download the needed sprite sheets of the best storyboard format and slice ``count`` frames.

    ``[]`` when the source exposes no storyboard (or a sheet cannot be fetched/decoded)."""
    import cv2
    import numpy as np

    fmt = pick_storyboard_format(storyboard_formats(info))
    if fmt is None or duration <= 0:
        return []
    tiles = storyboard_tiles(fmt, duration)
    chosen = [tiles[i] for i in select_evenly(len(tiles), count)]
    tw, th, cols = int(fmt["width"]), int(fmt["height"]), int(fmt["columns"])
    headers = {str(k): str(v) for k, v in (fmt.get("http_headers") or {}).items()}
    out_dir = storyboard_dir(media_key)
    out_dir.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    http = client or httpx.Client(timeout=20.0, follow_redirects=True)
    frames: list[StoryboardFrame] = []
    sheets: dict[int, Any] = {}
    try:
        for n, (frag, pos, t) in enumerate(chosen):
            if token:
                token.raise_if_cancelled()
            if frag not in sheets:
                try:
                    data = _download_sheet(http, str(fmt["fragments"][frag]["url"]), headers)
                except (httpx.HTTPError, AppError) as exc:
                    log.info("storyboard sheet failed", extra=ctx(key=media_key, fragment=frag, reason=str(exc)))
                    return []
                img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if img is None:
                    log.info("storyboard sheet undecodable", extra=ctx(key=media_key, fragment=frag))
                    return []
                sheets = {frag: img}  # sheets are consumed in order: keep only the current one
            sheet = sheets[frag]
            r, c = divmod(pos, cols)
            sh, sw = sheet.shape[:2]
            if sw < cols * tw:  # tiles smaller than declared: derive from the sheet width
                tw = sw // cols
                th = max(1, round(tw * int(fmt["height"]) / int(fmt["width"])))
            y0, x0 = r * th, c * tw
            if y0 + th > sh or x0 + tw > sw:
                continue  # last sheet shorter than expected
            name = f"n{count}_{n:03d}.jpg"
            _write_jpeg(sheet[y0:y0 + th, x0:x0 + tw], out_dir / name)
            frames.append(StoryboardFrame(t=t, url=frame_url(media_key, name)))
    finally:
        if own_client:
            http.close()
    return frames


# --------------------------------------------------------------------------- local files
def frame_times(duration: float, count: int) -> list[float]:
    """``count`` evenly spaced times at the centre of equal slices of ``[0, duration)``."""
    if duration <= 0 or count <= 0:
        return []
    return [round((i + 0.5) * duration / count, 3) for i in range(count)]


def local_storyboard_frames(path: Path, media_key: str, count: int, duration: float,
                            token: CancelToken | None = None) -> list[StoryboardFrame]:
    """Grab ``count`` frames (160 px wide JPEG) with input-seeking FFmpeg, ≤ 2 processes at a time."""
    out_dir = storyboard_dir(media_key)
    out_dir.mkdir(parents=True, exist_ok=True)
    times = frame_times(duration, count)

    def _grab(item: tuple[int, float]) -> StoryboardFrame | None:
        n, t = item
        if token:
            token.raise_if_cancelled()
        name = f"n{count}_{n:03d}.jpg"
        out = out_dir / name
        tmp = out_dir / f".{name}.tmp.jpg"
        try:
            run_ffmpeg(["-ss", f"{t:.3f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-an", "-sn",
                        "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "5", str(tmp)], token=token)
        except AppError as exc:
            if exc.code == ErrorCode.CANCELLED:
                raise
            log.info("storyboard frame failed", extra=ctx(path=str(path), t=t, reason=exc.message))
            tmp.unlink(missing_ok=True)
            return None
        if not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return None
        tmp.replace(out)
        return StoryboardFrame(t=t, url=frame_url(media_key, name))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_grab, enumerate(times)))
    return [f for f in results if f is not None]


# --------------------------------------------------------------------------- entry points
def build_url_storyboard(url: str, count: int = 60, token: CancelToken | None = None) -> Storyboard:
    from app.services.metadata import (
        classify_url,
        extract_ytdlp_info,
        media_key_for_url,
        metadata_from_info,
        normalize_url,
        youtube_video_id,
    )

    normalized = normalize_url(url)
    if classify_url(normalized) == SourceType.YOUTUBE:
        vid = youtube_video_id(normalized)
        if vid:
            cached = _load_cached(f"yt-{vid}", count)
            if cached is not None:
                return cached
    info = extract_ytdlp_info(normalized, token)
    meta = metadata_from_info(info, normalized)
    key = media_key_for_url(meta)
    cached = _load_cached(key, count)
    if cached is not None:
        return cached
    duration = float(meta.duration or 0.0)
    frames = youtube_storyboard_frames(info, key, count, duration, token)
    sb = Storyboard(duration=duration, frames=frames, chapters=chapters_from_info(info, duration or None))
    if frames or not storyboard_formats(info):  # don't cache a transient sheet-download failure
        _save(key, count, sb)
    log.info("storyboard built", extra=ctx(key=key, frames=len(frames), chapters=len(sb.chapters)))
    return sb


def build_file_storyboard(path: Path, count: int = 60, token: CancelToken | None = None,
                          media_key: str | None = None, duration: float | None = None) -> Storyboard:
    from app.services.metadata import media_key_for_file, probe_media

    path = Path(path)
    if not path.is_file():
        raise AppError(ErrorCode.NOT_FOUND, "Uploaded file not found", details={"path": str(path)})
    key = media_key or media_key_for_file(path)
    cached = _load_cached(key, count)
    if cached is not None:
        return cached
    if not duration:
        duration = probe_media(path, token).duration
    frames = local_storyboard_frames(path, key, count, float(duration), token)
    sb = Storyboard(duration=float(duration), frames=frames,
                    chapters=chapters_from_file(path, float(duration), token))
    if frames:
        _save(key, count, sb)
    log.info("storyboard built", extra=ctx(key=key, frames=len(frames), chapters=len(sb.chapters)))
    return sb


def build_storyboard(*, url: str | None = None, path: Path | None = None, count: int = 60,
                     token: CancelToken | None = None, media_key: str | None = None,
                     duration: float | None = None) -> Storyboard:
    """Storyboard of a URL (no video download) or of a local file (exactly one of ``url`` / ``path``)."""
    if (url is None) == (path is None):
        raise AppError(ErrorCode.VALIDATION, "Provide exactly one of url or path")
    if url is not None:
        return build_url_storyboard(url, count, token)
    assert path is not None
    return build_file_storyboard(path, count, token, media_key=media_key, duration=duration)
