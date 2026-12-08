from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.schemas.common import SourceType
from app.schemas.media import MediaInfo, SourceMetadata
from app.services.metadata import (
    classify_url,
    estimate_download_size,
    local_metadata,
    map_ytdlp_error,
    media_key_for_file,
    media_key_for_url,
    metadata_from_info,
    normalize_url,
    parse_ffprobe,
    probe_media,
    youtube_video_id,
)

VID = "R6MlUcmOul8"
CANON = f"https://www.youtube.com/watch?v={VID}"


# --------------------------------------------------------------------------- URL classification
@pytest.mark.parametrize(
    ("url", "kind", "normalized"),
    [
        (f"https://www.youtube.com/watch?v={VID}", SourceType.YOUTUBE, CANON),
        (f"https://youtube.com/watch?v={VID}&t=42s", SourceType.YOUTUBE, CANON),
        (f"https://www.youtube.com/watch?v={VID}&list=PL123&index=4", SourceType.YOUTUBE, CANON),
        (f"https://youtu.be/{VID}", SourceType.YOUTUBE, CANON),
        (f"https://youtu.be/{VID}?si=abc&list=PLx", SourceType.YOUTUBE, CANON),
        (f"https://www.youtube.com/shorts/{VID}", SourceType.YOUTUBE, CANON),
        (f"https://m.youtube.com/watch?v={VID}", SourceType.YOUTUBE, CANON),
        (f"https://music.youtube.com/watch?v={VID}&feature=share", SourceType.YOUTUBE, CANON),
        (f"https://www.youtube.com/embed/{VID}", SourceType.YOUTUBE, CANON),
        (f"https://www.youtube.com/live/{VID}", SourceType.YOUTUBE, CANON),
        (f"  youtube.com/watch?v={VID}  ", SourceType.YOUTUBE, CANON),
        ("https://vimeo.com/76979871", SourceType.URL, "https://vimeo.com/76979871"),
        ("http://example.org/video.mp4#t=10", SourceType.URL, "http://example.org/video.mp4"),
        ("https://example.org/watch?id=3&list=abc", SourceType.URL, "https://example.org/watch?id=3"),
    ],
)
def test_classify_and_normalize(url: str, kind: SourceType, normalized: str) -> None:
    assert classify_url(url) == kind
    assert normalize_url(url) == normalized


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not a url",
        "ftp://example.org/video.mp4",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://",
        "https:///path",
        "https://exa mple.org/x",
        "https://example..org/x",
        "https://example.org:99999/x",
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/watch",
        "https://" + "a" * 3000 + ".com",
    ],
)
def test_invalid_urls(url: str) -> None:
    with pytest.raises(AppError) as ei:
        classify_url(url)
    assert ei.value.code == ErrorCode.INVALID_URL


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/playlist?list=PL123",
        "https://www.youtube.com/@BlenderOfficial",
        "https://www.youtube.com/results?search_query=blender",
    ],
)
def test_youtube_non_video_pages_unsupported(url: str) -> None:
    with pytest.raises(AppError) as ei:
        classify_url(url)
    assert ei.value.code == ErrorCode.UNSUPPORTED_SOURCE


def test_youtube_video_id() -> None:
    assert youtube_video_id(f"https://youtu.be/{VID}") == VID
    assert youtube_video_id("https://example.org/watch?v=R6MlUcmOul8") is None


# --------------------------------------------------------------------------- yt-dlp error mapping
def _dl_error(msg: str) -> Exception:
    from yt_dlp.utils import DownloadError

    return DownloadError(f"ERROR: [youtube] {VID}: {msg}")


@pytest.mark.parametrize(
    ("msg", "code", "recoverable"),
    [
        ("Private video. Sign in if you've been granted access to this video", ErrorCode.VIDEO_PRIVATE, False),
        ("Video unavailable. This video is private", ErrorCode.VIDEO_PRIVATE, False),
        ("Video unavailable", ErrorCode.VIDEO_UNAVAILABLE, False),
        ("Video unavailable. This video has been removed by the uploader", ErrorCode.VIDEO_UNAVAILABLE, False),
        ("This video does not exist.", ErrorCode.VIDEO_UNAVAILABLE, False),
        ("Unable to download webpage: HTTP Error 404: Not Found", ErrorCode.VIDEO_UNAVAILABLE, False),
        ("This video is no longer available because the YouTube account has been terminated",
         ErrorCode.VIDEO_UNAVAILABLE, False),
        ("The uploader has not made this video available in your country", ErrorCode.VIDEO_UNAVAILABLE, False),
        ("This video is DRM protected", ErrorCode.VIDEO_DRM, False),
        ("Sign in to confirm your age. This video may be inappropriate for some users.",
         ErrorCode.LOGIN_REQUIRED, False),
        ("Join this channel to get access to members-only content like this video", ErrorCode.LOGIN_REQUIRED, False),
        ("This video is only available for registered users. Use --cookies for the authentication",
         ErrorCode.LOGIN_REQUIRED, False),
        ("This live event will begin in 3 hours.", ErrorCode.UNSUPPORTED_SOURCE, False),
        ("Sign in to confirm you're not a bot.", ErrorCode.DOWNLOAD_FAILED, True),
        ("Unable to download webpage: <urlopen error [Errno 8] nodename nor servname provided>",
         ErrorCode.DOWNLOAD_FAILED, True),
        ("Read timed out.", ErrorCode.DOWNLOAD_FAILED, True),
        ("HTTP Error 503: Service Unavailable", ErrorCode.DOWNLOAD_FAILED, True),
        ("something entirely unexpected", ErrorCode.DOWNLOAD_FAILED, True),
    ],
)
def test_error_mapping(msg: str, code: ErrorCode, recoverable: bool) -> None:
    err = map_ytdlp_error(_dl_error(msg), CANON)
    assert err.code == code, msg
    assert err.recoverable is recoverable
    assert err.details["url"] == CANON
    assert "ERROR:" not in err.details["reason"]


def test_error_mapping_unsupported_url_and_extractor_error() -> None:
    from yt_dlp.utils import ExtractorError, UnsupportedError

    assert map_ytdlp_error(UnsupportedError("https://example.org/x")).code == ErrorCode.UNSUPPORTED_SOURCE
    assert map_ytdlp_error(ExtractorError("Private video", expected=True)).code == ErrorCode.VIDEO_PRIVATE


def test_error_mapping_network_cause() -> None:
    from yt_dlp.networking.exceptions import TransportError

    err = map_ytdlp_error(TransportError("boom"))
    assert err.code == ErrorCode.DOWNLOAD_FAILED and err.recoverable


def test_age_word_boundary_does_not_match_page() -> None:
    # "page" contains "age": must not be classified as an age gate
    err = map_ytdlp_error(_dl_error("Unable to extract initial page data"))
    assert err.code == ErrorCode.DOWNLOAD_FAILED


# --------------------------------------------------------------------------- yt-dlp info → SourceMetadata
def _yt_info(**over: object) -> dict[str, object]:
    info: dict[str, object] = {
        "id": VID,
        "extractor": "youtube",
        "extractor_key": "Youtube",
        "webpage_url": CANON,
        "title": "Tears of Steel",
        "uploader": "Blender",
        "uploader_url": "https://www.youtube.com/@BlenderOfficial",
        "duration": 734,
        "thumbnail": "https://i.ytimg.com/vi/x/maxresdefault.jpg",
        "description": "released under Creative Commons",
        "upload_date": "20120926",
        "view_count": 10,
        "width": 1920,
        "height": 800,
        "fps": 24.0,
        "license": None,
        "is_live": False,
        "live_status": "not_live",
        "availability": "public",
        "language": "en",
        "chapters": [{"start_time": 0, "end_time": 60.5, "title": "Intro"}],
        "requested_formats": [
            {"format_id": "137", "vcodec": "avc1", "acodec": "none", "filesize": None, "tbr": 4000.0},
            {"format_id": "140", "vcodec": "none", "acodec": "mp4a", "filesize": 11_000_000},
        ],
    }
    info.update(over)
    return info


def test_metadata_from_info() -> None:
    meta = metadata_from_info(_yt_info(), CANON)
    assert meta.source_type == SourceType.YOUTUBE
    assert meta.extractor == "youtube"
    assert (meta.width, meta.height, meta.fps) == (1920, 800, 24.0)
    assert meta.chapters == [{"start": 0.0, "end": 60.5, "title": "Intro"}]
    # 4000 kbps * 734 s / 8 + 11 MB of audio
    assert meta.filesize_approx == (4000 * 125 * 734) + 11_000_000
    assert media_key_for_url(meta) == f"yt-{VID}"


def test_metadata_from_info_fallback_dims_and_other_site() -> None:
    info = _yt_info(extractor="Vimeo", extractor_key="Vimeo", id="76979871", width=None, height=None, fps=None,
                    formats=[{"vcodec": "h264", "height": 720, "width": 1280, "fps": 25},
                             {"vcodec": "h264", "height": 1080, "width": 1920, "fps": 25},
                             {"vcodec": "none", "acodec": "aac"}],
                    requested_formats=None, filesize=None, tbr=None)
    meta = metadata_from_info(info, "https://vimeo.com/76979871")
    assert meta.source_type == SourceType.URL
    assert (meta.width, meta.height, meta.fps) == (1920, 1080, 25.0)
    assert meta.filesize_approx is None
    assert media_key_for_url(meta) == "vimeo-76979871"


def test_estimate_download_size_unknown() -> None:
    assert estimate_download_size({"duration": None, "requested_formats": [{"format_id": "1"}]}) is None


# --------------------------------------------------------------------------- ffprobe parsing
def _probe_json(**video_over: object) -> dict[str, object]:
    video: dict[str, object] = {
        "index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
        "avg_frame_rate": "30000/1001", "r_frame_rate": "30000/1001", "duration": "10.01",
    }
    video.update(video_over)
    return {
        "streams": [
            video,
            {"index": 1, "codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
        ],
        "format": {"format_name": "mov,mp4", "duration": "10.010000"},
    }


def test_parse_ffprobe_basic() -> None:
    info = parse_ffprobe(_probe_json(), Path("/x.mp4"), 123)
    assert (info.width, info.height, info.rotation) == (1920, 1080, 0)
    assert info.fps == pytest.approx(29.97, abs=0.01)
    assert info.has_audio and info.audio_codec == "aac" and info.sample_rate == 48000


def test_parse_ffprobe_rotation_side_data_swaps_dims() -> None:
    data = _probe_json(side_data_list=[{"side_data_type": "Display Matrix", "rotation": -90}])
    info = parse_ffprobe(data, Path("/x.mov"), 1)
    assert (info.width, info.height, info.rotation) == (1080, 1920, 90)


def test_parse_ffprobe_rotation_tag() -> None:
    info = parse_ffprobe(_probe_json(tags={"rotate": "180"}), Path("/x.mov"), 1)
    assert (info.width, info.height, info.rotation) == (1920, 1080, 180)


def test_parse_ffprobe_fps_fallback_to_r_frame_rate() -> None:
    info = parse_ffprobe(_probe_json(avg_frame_rate="0/0", r_frame_rate="25/1"), Path("/x.mkv"), 1)
    assert info.fps == 25.0


def test_parse_ffprobe_cover_art_is_not_video() -> None:
    data = {
        "streams": [
            {"index": 0, "codec_type": "audio", "codec_name": "mp3"},
            {"index": 1, "codec_type": "video", "codec_name": "mjpeg", "width": 500, "height": 500,
             "disposition": {"attached_pic": 1}},
        ],
        "format": {"format_name": "mp3", "duration": "100"},
    }
    with pytest.raises(AppError) as ei:
        parse_ffprobe(data, Path("/x.mp3"), 1)
    assert ei.value.code == ErrorCode.NO_VIDEO_STREAM


# --------------------------------------------------------------------------- real ffprobe on lavfi media
needs_ffmpeg = pytest.mark.skipif(
    not Path(get_settings().ffmpeg_bin).exists() and not shutil.which(get_settings().ffmpeg_bin),
    reason="ffmpeg not available",
)


def _ffmpeg(*args: str) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@needs_ffmpeg
def test_probe_media_lavfi(tmp_path: Path) -> None:
    out = tmp_path / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-f", "lavfi", "-i", "sine=frequency=440",
            "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out))
    info = probe_media(out)
    assert (info.width, info.height) == (320, 180)
    assert info.fps == 25.0
    assert info.has_audio and info.audio_codec == "aac"
    assert info.duration == pytest.approx(2.0, abs=0.1)
    assert info.size_bytes == out.stat().st_size
    meta = local_metadata(out, "My  Great_Video.final.mp4", info)
    assert meta.source_type == SourceType.LOCAL
    assert meta.title == "My Great_Video.final"
    assert meta.duration == info.duration


@needs_ffmpeg
def test_probe_media_audio_only(tmp_path: Path) -> None:
    out = tmp_path / "a.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:a", "aac", str(out))
    with pytest.raises(AppError) as ei:
        probe_media(out)
    assert ei.value.code == ErrorCode.NO_VIDEO_STREAM


def test_probe_media_garbage_and_missing(tmp_path: Path) -> None:
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"this is not a video" * 100)
    with pytest.raises(AppError) as ei:
        probe_media(bad)
    assert ei.value.code == ErrorCode.INVALID_MEDIA
    with pytest.raises(AppError) as ei2:
        probe_media(tmp_path / "missing.mp4")
    assert ei2.value.code == ErrorCode.INVALID_MEDIA


# --------------------------------------------------------------------------- media keys
def test_media_key_for_file(tmp_path: Path) -> None:
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    payload = bytes(range(256)) * 50_000  # ~12.8 MB → head + tail hashed
    a.write_bytes(payload)
    b.write_bytes(payload)
    assert media_key_for_file(a) == media_key_for_file(b)  # identity is content, not name/mtime
    assert media_key_for_file(a).startswith("file-")
    b.write_bytes(payload[:-1] + b"\x00")  # different tail, same size
    assert media_key_for_file(a) != media_key_for_file(b)


def test_media_key_for_url_without_id() -> None:
    meta = SourceMetadata(source_type=SourceType.URL, url="https://example.org/v.mp4", title="v")
    key = media_key_for_url(meta)
    assert key.startswith("url-") and key == media_key_for_url(meta)


def test_local_metadata_empty_name() -> None:
    info = MediaInfo(path="/x", duration=1, size_bytes=1, format_name="mp4", width=2, height=2, fps=25,
                     has_audio=False)
    assert local_metadata(Path("/x"), ".mp4", info).title  # never empty


def test_parse_ffprobe_keeps_descriptive_tags_for_attribution() -> None:
    from app.services.metadata import local_metadata

    data = _probe_json()
    data["format"]["tags"] = {"ARTIST": "Blender Foundation", "copyright": "CC BY 3.0", "encoder": "Lavf",
                              "major_brand": "qt"}
    info = parse_ffprobe(data, Path("/x.mov"), 1)
    assert info.tags == {"artist": "Blender Foundation", "copyright": "CC BY 3.0"}
    meta = local_metadata(Path("/x.mov"), "My Film.mov", info)
    assert meta.author == "Blender Foundation" and meta.license == "CC BY 3.0"
