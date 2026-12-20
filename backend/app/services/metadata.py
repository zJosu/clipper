"""Source metadata: URL classification, yt-dlp metadata extraction (no download) and ffprobe media probing.

All functions are synchronous; the pipeline calls them through ``asyncio.to_thread``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken, run_command
from app.logging_setup import ctx
from app.schemas.common import SourceType
from app.schemas.media import MediaInfo, MediaStream, SourceMetadata

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- URL classification

_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_YT_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_PATH_ID_RE = re.compile(r"^/(?:shorts|embed|live|v|e)/([A-Za-z0-9_-]{11})(?:[/?#]|$)")
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(?:\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")
# Query parameters that turn a single-video URL into a playlist / radio context.
_PLAYLIST_PARAMS = {"list", "index", "start_radio", "pp", "playnext", "feature", "si"}
_MAX_URL_LEN = 2048


def _invalid(url: str, reason: str) -> AppError:
    return AppError(ErrorCode.INVALID_URL, f"Invalid URL: {reason}", details={"url": url[:300]})


def _split_checked(url: str) -> tuple[str, Any]:
    """Validate basic URL syntax and return (stripped url, SplitResult)."""
    if not isinstance(url, str) or not url.strip():
        raise _invalid(str(url or ""), "the URL is empty")
    u = url.strip()
    if len(u) > _MAX_URL_LEN:
        raise _invalid(u, "the URL is too long")
    if any(c.isspace() for c in u):
        raise _invalid(u, "the URL contains whitespace")
    if "://" not in u and re.match(r"^(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/", u, re.I):
        u = "https://" + u  # tolerate pasted links without scheme for YouTube
    try:
        parts = urlsplit(u)
        host = parts.hostname
        _ = parts.port  # raises ValueError for malformed ports
    except ValueError as exc:
        raise _invalid(u, "malformed URL") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise _invalid(u, "only http(s) links are supported")
    if not host:
        raise _invalid(u, "the URL has no host")
    if not _is_valid_host(host):
        raise _invalid(u, f"'{host}' is not a valid host name")
    return u, parts


def _is_valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if not _HOSTNAME_RE.match(host):
        return False
    return "." in host or host == "localhost"


def youtube_video_id(url: str) -> str | None:
    """Extract the 11-char video id from any supported YouTube URL form, or ``None``."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host in _YT_SHORT_HOSTS:
        vid = parts.path.lstrip("/").split("/")[0]
        return vid if _YT_ID_RE.match(vid) else None
    if host in _YT_HOSTS:
        if parts.path.rstrip("/") in ("/watch", ""):
            vid = (parse_qs(parts.query).get("v") or [""])[0]
            return vid if _YT_ID_RE.match(vid) else None
        m = _YT_PATH_ID_RE.match(parts.path)
        if m:
            return m.group(1)
    return None


def _is_youtube_host(host: str) -> bool:
    host = host.lower()
    return host in _YT_HOSTS or host in _YT_SHORT_HOSTS


def normalize_url(url: str) -> str:
    """Validate and canonicalise a source URL.

    YouTube links (watch, youtu.be, shorts, embed, live, m./music.) become ``https://www.youtube.com/watch?v=<id>``
    (playlist / radio parameters are dropped: only the single video is imported). Other http(s) URLs are returned
    without fragment and without playlist parameters; yt-dlp validates them later.
    """
    u, parts = _split_checked(url)
    host = (parts.hostname or "").lower()
    if _is_youtube_host(host):
        vid = youtube_video_id(u)
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
        q = parse_qs(parts.query)
        if parts.path.rstrip("/") == "/playlist" or "list" in q:
            raise AppError(
                ErrorCode.UNSUPPORTED_SOURCE,
                "Playlists are not supported: paste the link of a single video",
                details={"url": u[:300]},
            )
        if parts.path.rstrip("/") in ("/watch", ""):
            raise _invalid(u, "the YouTube link does not contain a valid video id")
        raise AppError(
            ErrorCode.UNSUPPORTED_SOURCE,
            "This YouTube link is not a single video (channel, search or feed pages are not supported)",
            details={"url": u[:300]},
        )
    query = [(k, v) for k, vs in parse_qs(parts.query, keep_blank_values=True).items() for v in vs
             if k.lower() not in ("list", "index", "start_radio")]
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or "/", urlencode(query), ""))


def classify_url(url: str) -> SourceType:
    """``SourceType.YOUTUBE`` for YouTube single-video links, ``SourceType.URL`` for any other http(s) URL.

    Raises ``INVALID_URL`` for empty / malformed / non-http URLs and ``UNSUPPORTED_SOURCE`` for YouTube playlist or
    channel pages.
    """
    normalized = normalize_url(url)
    host = (urlsplit(normalized).hostname or "").lower()
    return SourceType.YOUTUBE if _is_youtube_host(host) else SourceType.URL


# --------------------------------------------------------------------------- yt-dlp error mapping

_NETWORK_HINTS = (
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "remote end closed",
    "network is unreachable",
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "getaddrinfo failed",
    "failed to resolve",
    "unable to connect",
    "ssl:",
    "certificate verify failed",
    "http error 429",
    "http error 500",
    "http error 502",
    "http error 503",
    "http error 504",
    "incompleteread",
    "unable to download webpage",
    "unable to download api page",
    "giving up after",
)


def _clean_ytdlp_message(msg: str) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg)  # ANSI colours
    msg = re.sub(r"^ERROR:\s*", "", msg.strip())
    msg = re.sub(r"\s*;?\s*please report this issue on.*$", "", msg, flags=re.I | re.S)
    return msg.strip()[:500]


def map_ytdlp_error(exc: BaseException, url: str | None = None) -> AppError:
    """Translate a yt-dlp exception (``DownloadError`` / ``ExtractorError`` / anything else) into an ``AppError``.

    Message-based on purpose: yt-dlp reports most site conditions only as text. Order matters (a private video's
    message also says "Sign in").
    """
    if isinstance(exc, AppError):
        return exc
    raw = _clean_ytdlp_message(str(exc) or type(exc).__name__)
    low = raw.lower()
    details: dict[str, Any] = {"reason": raw}
    if url:
        details["url"] = url[:300]

    if "private video" in low or "video is private" in low or "this video has been made private" in low:
        return AppError(ErrorCode.VIDEO_PRIVATE, "This video is private and cannot be imported", details=details)
    if re.search(r"\bdrm\b", low):
        return AppError(
            ErrorCode.VIDEO_DRM, "This video is DRM-protected; protected content cannot be imported", details=details
        )
    if "unsupported url" in low:
        return AppError(ErrorCode.UNSUPPORTED_SOURCE, "This site or link is not supported", details=details)
    if "is not a valid url" in low:
        return AppError(ErrorCode.INVALID_URL, "Invalid URL", details=details)
    if (
        "this live event will begin" in low
        or "premieres in" in low
        or "is_upcoming" in low
        or "live stream" in low
        or "is live" in low
        or "not currently live" in low
    ):
        return AppError(
            ErrorCode.UNSUPPORTED_SOURCE,
            "Live streams and upcoming premieres are not supported; try again once the video is published",
            details=details,
        )
    if "not a bot" in low:
        return AppError(
            ErrorCode.DOWNLOAD_FAILED,
            "The video site is temporarily rate-limiting requests from this computer; wait a while and retry",
            recoverable=True,
            details=details,
        )
    if (
        "sign in" in low
        or "login" in low
        or "log in" in low
        or "logged-in" in low
        or "members-only" in low
        or "members only" in low
        or "join this channel" in low
        or "requires payment" in low
        or re.search(r"\bage\b|age[- ]restricted|age[- ]gate|inappropriate for some users", low)
        or "authentication" in low
        or "cookies" in low
    ):
        return AppError(
            ErrorCode.LOGIN_REQUIRED,
            "This video requires signing in (age-restricted, members-only or account-gated); "
            "it cannot be imported without the owner's access",
            details=details,
        )
    if re.search(r"http error (?:429|5\d\d)", low):
        return AppError(
            ErrorCode.DOWNLOAD_FAILED,
            "The video site is temporarily unavailable or rate-limiting requests; retry later",
            recoverable=True,
            details=details,
        )
    if (
        "unavailable" in low
        or "not available" in low
        or "your country" in low
        or "geo restrict" in low
        or "geo-restrict" in low
        or "no longer available" in low
        or "removed" in low
        or "deleted" in low
        or "does not exist" in low
        or "terminated" in low
        or "http error 404" in low
        or "http error 410" in low
        or "not found" in low
        or "copyright claim" in low
    ):
        return AppError(ErrorCode.VIDEO_UNAVAILABLE, "This video is unavailable", details=details)
    if _is_network_error(exc) or any(h in low for h in _NETWORK_HINTS):
        return AppError(
            ErrorCode.DOWNLOAD_FAILED,
            "Network error while contacting the video site; check your connection and retry",
            recoverable=True,
            details=details,
        )
    return AppError(ErrorCode.DOWNLOAD_FAILED, f"yt-dlp failed: {raw}", recoverable=True, details=details)


def _is_network_error(exc: BaseException) -> bool:
    try:
        from yt_dlp.networking.exceptions import TransportError
    except ImportError:  # pragma: no cover - yt-dlp layout changed
        return False
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, TransportError | TimeoutError | ConnectionError):
            return True
        exc_info = getattr(cur, "exc_info", None)
        nxt = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) > 1 else None
        cur = nxt if isinstance(nxt, BaseException) and nxt is not cur else (cur.__cause__ or cur.__context__)
    return False


# --------------------------------------------------------------------------- yt-dlp metadata

# Format selection shared by metadata (size/resolution estimates) and the actual download.
# Highest resolution / fps first; at equal quality prefer H.264 + AAC (plays everywhere and fits in MP4).
DOWNLOAD_FORMAT = "bestvideo*+bestaudio/best"
DOWNLOAD_FORMAT_SORT = ["res", "fps", "vcodec:h264", "acodec:aac"]

YTDLP_BASE_OPTS: dict[str, Any] = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "noprogress": True,
    # Never bypass geographic restrictions (yt-dlp would otherwise fake an X-Forwarded-For header).
    "geo_bypass": False,
    "socket_timeout": 30,
    "retries": 5,
}


def ytdlp_options(**extra: Any) -> dict[str, Any]:
    opts = dict(YTDLP_BASE_OPTS)
    opts.update(extra)
    # Defensive: options that would circumvent access control are never allowed.
    for forbidden in ("cookiefile", "cookiesfrombrowser", "username", "password", "usenetrc", "geo_bypass_country",
                      "geo_bypass_ip_block"):
        opts.pop(forbidden, None)
    return opts


def extract_ytdlp_info(url: str, token: CancelToken | None = None) -> dict[str, Any]:
    """Run ``extract_info(download=False)`` for a single video and return the (sanitised-type) info dict."""
    import yt_dlp

    if token:
        token.raise_if_cancelled()
    try:
        opts = ytdlp_options(skip_download=True, format=DOWNLOAD_FORMAT, format_sort=DOWNLOAD_FORMAT_SORT)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        err = map_ytdlp_error(exc, url)
        log.warning("yt-dlp metadata failed", extra=ctx(url=url, code=err.code.value, reason=str(exc)[:300]))
        raise err from exc
    if token:
        token.raise_if_cancelled()
    if not isinstance(info, dict):
        raise AppError(ErrorCode.UNSUPPORTED_SOURCE, "No video information found at this URL", details={"url": url})
    if info.get("_type") in ("playlist", "multi_video"):
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        if len(entries) != 1:
            raise AppError(
                ErrorCode.UNSUPPORTED_SOURCE,
                "This link contains several videos; paste the link of a single video",
                details={"url": url, "entries": len(entries)},
            )
        info = entries[0]
    _check_live_and_drm(info, url)
    return info


def _check_live_and_drm(info: dict[str, Any], url: str) -> None:
    live_status = info.get("live_status")
    if info.get("is_live") or live_status in ("is_live", "is_upcoming", "post_live"):
        raise AppError(
            ErrorCode.UNSUPPORTED_SOURCE,
            "Live streams (and streams still being processed) are not supported; "
            "try again once the recording is published",
            details={"url": url, "live_status": live_status},
        )
    formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
    if formats and all(f.get("has_drm") for f in formats):
        raise AppError(
            ErrorCode.VIDEO_DRM, "This video is DRM-protected; protected content cannot be imported",
            details={"url": url},
        )


_HEIGHT_BITRATE_KBPS = ((480, 2_500), (720, 5_000), (1080, 8_000), (1440, 16_000), (2160, 40_000))


def estimate_bitrate_kbps(height: int | None) -> int:
    """Rough upper-bound bitrate for disk-space checks when the platform reports no size (video + audio)."""
    h = height or 1080
    for max_h, kbps in _HEIGHT_BITRATE_KBPS:
        if h <= max_h:
            return kbps + 192
    return 60_000 + 192


def _format_size(fmt: dict[str, Any], duration: float | None) -> int | None:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return int(size)
    tbr = fmt.get("tbr") or ((fmt.get("vbr") or 0) + (fmt.get("abr") or 0))
    if tbr and duration:
        return int(float(tbr) * 1000 / 8 * float(duration))
    return None


def format_size(fmt: dict[str, Any], duration: float | None) -> int | None:
    """Bytes of one yt-dlp format: reported size, else bitrate × duration (``None`` when unknown)."""
    return _format_size(fmt, duration)


def requested_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    fmts = info.get("requested_formats")
    if isinstance(fmts, list) and fmts:
        return [f for f in fmts if isinstance(f, dict)]
    return [info]


def estimate_download_size(info: dict[str, Any]) -> int | None:
    """Bytes of the formats yt-dlp selected (video + audio), from reported sizes or bitrate × duration."""
    duration = info.get("duration")
    total = 0
    for f in requested_formats(info):
        s = _format_size(f, duration)
        if s is None:
            return None
        total += s
    return total or None


def _best_video_dims(info: dict[str, Any]) -> tuple[int | None, int | None, float | None]:
    w, h, fps = info.get("width"), info.get("height"), info.get("fps")
    if w and h:
        return int(w), int(h), float(fps) if fps else None
    best: dict[str, Any] | None = None
    for f in info.get("formats") or []:
        if not isinstance(f, dict) or f.get("vcodec") == "none" or not f.get("height"):
            continue
        if best is None or (f.get("height") or 0, f.get("fps") or 0) > (best.get("height") or 0, best.get("fps") or 0):
            best = f
    if best is None:
        return None, None, float(fps) if fps else None
    bw, bh = best.get("width"), best.get("height")
    return (int(bw) if bw else None, int(bh) if bh else None, float(best["fps"]) if best.get("fps") else None)


def _chapters(info: dict[str, Any]) -> list[dict[str, float | str]]:
    out: list[dict[str, float | str]] = []
    for ch in info.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        try:
            out.append({
                "start": float(ch.get("start_time") or 0.0),
                "end": float(ch.get("end_time") or 0.0),
                "title": str(ch.get("title") or ""),
            })
        except (TypeError, ValueError):
            continue
    return out


def _heatmap(info: dict[str, Any]) -> list[dict[str, float]]:
    """yt-dlp ``heatmap`` (YouTube "Most replayed"): ``[{start_time, end_time, value}]`` → ``[{start, end, value}]``."""
    out: list[dict[str, float]] = []
    for b in info.get("heatmap") or []:
        if not isinstance(b, dict):
            continue
        try:
            s, e, v = float(b["start_time"]), float(b["end_time"]), float(b["value"])
        except (KeyError, TypeError, ValueError):
            continue
        if e > s:
            out.append({"start": round(s, 3), "end": round(e, 3), "value": round(min(max(v, 0.0), 1.0), 4)})
    return out


def metadata_from_info(info: dict[str, Any], url: str) -> SourceMetadata:
    """Map a yt-dlp info dict to ``SourceMetadata`` (pure; unit-testable with a fixture dict)."""
    extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower() or None
    is_yt = bool(extractor and extractor.startswith("youtube"))
    width, height, fps = _best_video_dims(info)
    duration = info.get("duration")
    view_count = info.get("view_count")
    return SourceMetadata(
        source_type=SourceType.YOUTUBE if is_yt else SourceType.URL,
        url=str(info.get("webpage_url") or url),
        video_id=str(info["id"]) if info.get("id") is not None else None,
        extractor="youtube" if is_yt else extractor,
        title=str(info.get("title") or info.get("fulltitle") or "Untitled video").strip() or "Untitled video",
        author=info.get("uploader") or info.get("channel") or info.get("creator"),
        author_url=info.get("uploader_url") or info.get("channel_url"),
        duration=float(duration) if duration else None,
        thumbnail_url=info.get("thumbnail"),
        description=info.get("description"),
        upload_date=info.get("upload_date"),
        view_count=int(view_count) if isinstance(view_count, int | float) else None,
        width=width,
        height=height,
        fps=fps,
        license=info.get("license"),
        is_live=bool(info.get("is_live")) or info.get("live_status") == "is_live",
        availability=info.get("availability"),
        filesize_approx=estimate_download_size(info),
        language=info.get("language"),
        chapters=_chapters(info),
        heatmap=_heatmap(info),
    )


def fetch_metadata(url: str, token: CancelToken | None = None) -> SourceMetadata:
    """Fetch metadata with yt-dlp without downloading anything (runs in the calling thread)."""
    normalized = normalize_url(url)
    info = extract_ytdlp_info(normalized, token)
    meta = metadata_from_info(info, normalized)
    log.info(
        "metadata fetched",
        extra=ctx(url=normalized, extractor=meta.extractor, video_id=meta.video_id, duration=meta.duration,
                  license=meta.license, availability=meta.availability),
    )
    return meta


# --------------------------------------------------------------------------- ffprobe

def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate in ("0/0", "0"):
        return None
    try:
        val = float(Fraction(rate))
    except (ValueError, ZeroDivisionError):
        return None
    return val if val > 0 else None


def _to_float(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f >= 0 else None  # NaN check


def _to_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _stream_rotation(stream: dict[str, Any]) -> int:
    """Clockwise display rotation in degrees (0/90/180/270)."""
    rot: float | None = None
    for sd in stream.get("side_data_list") or []:
        if isinstance(sd, dict) and sd.get("rotation") is not None:
            try:
                rot = -float(sd["rotation"])  # display-matrix rotation is counter-clockwise
            except (TypeError, ValueError):
                continue
            break
    if rot is None:
        tag = (stream.get("tags") or {}).get("rotate")
        if tag is not None:
            try:
                rot = float(tag)
            except ValueError:
                rot = None
    if rot is None:
        return 0
    return int(round(rot / 90.0) * 90) % 360


def parse_ffprobe(data: dict[str, Any], path: Path, size_bytes: int) -> MediaInfo:
    """Build ``MediaInfo`` from ffprobe JSON (pure). Width/height are *display* dimensions (rotation applied)."""
    streams_raw = [s for s in (data.get("streams") or []) if isinstance(s, dict)]
    fmt = data.get("format") or {}
    streams: list[MediaStream] = []
    video: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None
    for s in streams_raw:
        ctype = str(s.get("codec_type") or "")
        is_cover = bool((s.get("disposition") or {}).get("attached_pic"))
        fps = (_parse_rate(s.get("avg_frame_rate")) or _parse_rate(s.get("r_frame_rate"))) if ctype == "video" else None
        streams.append(MediaStream(
            index=_to_int(s.get("index")) or 0,
            codec_type=ctype,
            codec_name=s.get("codec_name"),
            width=_to_int(s.get("width")),
            height=_to_int(s.get("height")),
            fps=round(fps, 3) if fps else None,
            sample_rate=_to_int(s.get("sample_rate")),
            channels=_to_int(s.get("channels")),
            duration=_to_float(s.get("duration")),
            bit_rate=_to_int(s.get("bit_rate")),
        ))
        if ctype == "video" and not is_cover and video is None and s.get("width") and s.get("height"):
            video = s
        elif ctype == "audio" and audio is None:
            audio = s
    if video is None:
        raise AppError(ErrorCode.NO_VIDEO_STREAM, "The file has no video stream", details={"path": str(path)})

    duration = _to_float(fmt.get("duration")) or _to_float(video.get("duration"))
    if not duration:
        tags = video.get("tags") or {}
        dur_tag = tags.get("DURATION") or tags.get("duration")
        if isinstance(dur_tag, str) and re.match(r"^\d+:\d+:\d+(\.\d+)?$", dur_tag):
            hh, mm, ss = dur_tag.split(":")
            duration = int(hh) * 3600 + int(mm) * 60 + float(ss)
    if not duration or duration <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "Could not determine the video duration", details={"path": str(path)})

    rotation = _stream_rotation(video)
    w, h = int(video["width"]), int(video["height"])
    if rotation in (90, 270):
        w, h = h, w
    fps = _parse_rate(video.get("avg_frame_rate")) or _parse_rate(video.get("r_frame_rate")) or 0.0
    if fps > 240:  # bogus timebase-like r_frame_rate (e.g. 90000/1)
        fps = _parse_rate(video.get("avg_frame_rate")) or 30.0
    return MediaInfo(
        path=str(path),
        duration=round(float(duration), 3),
        size_bytes=size_bytes,
        format_name=str(fmt.get("format_name") or ""),
        width=w,
        height=h,
        fps=round(fps, 3),
        video_codec=video.get("codec_name"),
        has_audio=audio is not None,
        audio_codec=audio.get("codec_name") if audio else None,
        sample_rate=_to_int(audio.get("sample_rate")) if audio else None,
        channels=_to_int(audio.get("channels")) if audio else None,
        rotation=rotation,
        streams=streams,
        tags=_descriptive_tags(fmt.get("tags")),
    )


_DESCRIPTIVE_TAGS = ("title", "artist", "album_artist", "author", "composer", "copyright", "license")


def _descriptive_tags(raw: Any) -> dict[str, str]:
    """Attribution-relevant container tags (keys lower-cased, values trimmed to 300 chars)."""
    if not isinstance(raw, dict):
        return {}
    lowered = {str(k).lower(): str(v).strip() for k, v in raw.items() if isinstance(v, str | int | float)}
    return {k: lowered[k][:300] for k in _DESCRIPTIVE_TAGS if lowered.get(k)}


def probe_media(path: Path, token: CancelToken | None = None) -> MediaInfo:
    """ffprobe a local media file → ``MediaInfo`` (``INVALID_MEDIA`` / ``NO_VIDEO_STREAM`` / ``FFMPEG_MISSING``)."""
    path = Path(path)
    if not path.is_file():
        raise AppError(ErrorCode.INVALID_MEDIA, "Media file not found", details={"path": str(path)})
    size = path.stat().st_size
    if size == 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "The media file is empty", details={"path": str(path)})
    binary = get_settings().ffprobe_bin
    cmd = [binary, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    try:
        res = run_command(cmd, token=token, timeout=120)
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.FFMPEG_MISSING, f"ffprobe not found at '{binary}'") from exc
    if res.returncode != 0:
        tail = (res.stderr or "").strip().splitlines()[-1:] or ["unknown error"]
        raise AppError(
            ErrorCode.INVALID_MEDIA,
            "The file is not a readable video",
            details={"path": str(path), "stderr": (res.stderr or "")[-2000:], "reason": tail[0]},
        )
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, "ffprobe returned invalid output", details={"path": str(path)}) from exc
    info = parse_ffprobe(data, path, size)
    log.info("media probed", extra=ctx(path=str(path), duration=info.duration, width=info.width,
                                        height=info.height, fps=info.fps, has_audio=info.has_audio))
    return info


# --------------------------------------------------------------------------- identity keys / local metadata

def media_key_for_url(meta: SourceMetadata) -> str:
    """Stable cache key of a remote video: ``yt-<id>`` for YouTube, ``<extractor>-<id>`` otherwise."""
    if meta.video_id:
        if meta.source_type == SourceType.YOUTUBE or (meta.extractor or "").startswith("youtube"):
            return f"yt-{meta.video_id}"
        extractor = re.sub(r"[^a-z0-9]+", "", (meta.extractor or "url").lower()) or "url"
        vid = re.sub(r"[^A-Za-z0-9_.-]", "_", meta.video_id)[:100]
        return f"{extractor}-{vid}"
    digest = hashlib.sha256((meta.url or meta.title).encode("utf-8")).hexdigest()[:32]
    return f"url-{digest}"


_KEY_HEAD_BYTES = 8 * 1024 * 1024
_KEY_TAIL_BYTES = 1024 * 1024


def media_key_for_file(path: Path) -> str:
    """Content identity of a local file: sha256(first 8 MB + last 1 MB + size).

    mtime is deliberately not included so re-uploading the same file reuses the cache.
    """
    path = Path(path)
    size = path.stat().st_size
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(_KEY_HEAD_BYTES))
        if size > _KEY_HEAD_BYTES + _KEY_TAIL_BYTES:
            f.seek(size - _KEY_TAIL_BYTES)
            h.update(f.read(_KEY_TAIL_BYTES))
    h.update(str(size).encode())
    return f"file-{h.hexdigest()[:40]}"


def title_from_filename(filename: str) -> str:
    stem = Path(filename).stem.strip()
    stem = re.sub(r"\s+", " ", stem)
    return stem[:300] or "Untitled video"


def local_metadata(path: Path, filename: str, info: MediaInfo) -> SourceMetadata:
    """Metadata for an uploaded file (title from the original filename's stem; author and copyright/license
    from the container tags when present)."""
    tags = info.tags
    return SourceMetadata(
        source_type=SourceType.LOCAL,
        url=None,
        video_id=None,
        extractor=None,
        title=title_from_filename(filename or Path(path).name),
        author=tags.get("artist") or tags.get("author") or tags.get("album_artist") or tags.get("composer"),
        license=tags.get("license") or tags.get("copyright"),
        duration=info.duration,
        width=info.width,
        height=info.height,
        fps=info.fps or None,
        filesize_approx=info.size_bytes,
    )
