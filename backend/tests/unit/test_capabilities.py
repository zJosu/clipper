from __future__ import annotations

from pathlib import Path

import pytest

from app.config import get_settings
from app.core import capabilities as capmod
from app.core.capabilities import (
    FFmpegCaps,
    list_font_families,
    model_installed,
    parse_encoders,
    parse_ffmpeg_version,
    parse_filters,
    read_font_family,
    whisper_model_cached,
)

FILTERS_TXT = """Filters:
  T.. = Timeline support
  .S. = Slice threading
  A = Audio input/output
 ... abuffer           |->A       Buffer audio frames, and make them accessible to the filterchain.
 .. ass               V->V       Render ASS subtitles onto input video using the libass library.
 TSC crop              V->V       Crop the input video.
 .. subtitles         V->V       Render text subtitles onto input video using the libass library.
"""

ENCODERS_TXT = """Encoders:
 V..... = Video
 A..... = Audio
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 V....D h264_videotoolbox    VideoToolbox H.264 Encoder (codec h264)
 A....D aac                  AAC (Advanced Audio Coding)
"""


def test_parsers() -> None:
    assert parse_ffmpeg_version("ffmpeg version 9.1 Copyright (c) 2000-2026") == "9.1"
    assert parse_ffmpeg_version("garbage") is None
    filters = parse_filters(FILTERS_TXT)
    assert {"ass", "subtitles", "crop", "abuffer"} <= filters
    assert "=" not in filters and "Timeline" not in filters
    encoders = parse_encoders(ENCODERS_TXT)
    assert encoders == {"libx264", "h264_videotoolbox", "aac"}


def test_ffmpeg_caps_real() -> None:
    caps = capmod.ffmpeg_caps()
    if not caps.ok:
        pytest.skip("ffmpeg not available")
    assert caps.version
    assert caps.has_libx264 or caps.has_videotoolbox


def test_ffmpeg_caps_missing_binary() -> None:
    caps = capmod._ffmpeg_caps_for("/nonexistent/ffmpeg")
    assert caps.ok is False and caps.error
    assert not caps.has_libass


@pytest.mark.parametrize(
    ("wanted", "available", "ok"),
    [
        ("qwen3.5:9b", ["qwen3.5:9b"], True),
        ("llama3", ["llama3:latest"], True),
        ("llama3:latest", ["llama3"], True),
        ("qwen3.5:9b", ["qwen3.5:4b", "qwen3.5"], False),
        ("", ["x"], False),
    ],
)
def test_model_installed(wanted: str, available: list[str], ok: bool) -> None:
    assert model_installed(wanted, available) is ok


def test_fonts() -> None:
    fonts_dir = get_settings().fonts_dir
    if not fonts_dir.is_dir():
        pytest.skip("no fonts dir")
    families = list_font_families(fonts_dir)
    assert "Bebas Neue" in families
    assert "Anton" in families
    assert read_font_family(fonts_dir / "Anton-Regular.ttf") == "Anton"


def test_font_garbage(tmp_path: Path) -> None:
    bad = tmp_path / "bad.ttf"
    bad.write_bytes(b"\x00\x01\x00\x00garbage")
    assert read_font_family(bad) is None
    assert list_font_families(tmp_path) == []
    assert list_font_families(tmp_path / "missing") == []


def test_whisper_local_dir(tmp_path: Path) -> None:
    assert whisper_model_cached(str(tmp_path))[0] is False
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "weights.safetensors").write_bytes(b"x")
    assert whisper_model_cached(str(tmp_path))[0] is True
    assert whisper_model_cached("nobody/not-a-real-model-xyz")[0] is False


async def test_get_capabilities_all_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def no_ollama(_url: str, timeout: float = 2.0) -> None:
        return None

    monkeypatch.setattr(capmod, "ollama_models", no_ollama)
    monkeypatch.setattr(capmod, "ffmpeg_caps", lambda: FFmpegCaps(path="/x/ffmpeg", ok=True, version="9",
                                                                  has_libx264=True))
    monkeypatch.setattr(capmod, "whisper_model_cached", lambda _m: (False, "not downloaded"))
    monkeypatch.setattr(capmod, "FACE_DETECTOR_PATH", tmp_path / "missing.onnx")
    monkeypatch.setattr(capmod, "list_font_families", lambda _d=None: [])
    caps = await capmod.get_capabilities(llm_model="m1", vision_model="v1")
    assert caps.ffmpeg_ok and not caps.has_libass
    assert not caps.ollama_reachable and caps.ollama_models == []
    assert caps.llm.name == "m1" and not caps.llm.installed
    assert caps.vision is not None and not caps.vision.installed
    assert not caps.whisper.installed and not caps.face_detector.installed
    text = " | ".join(caps.warnings)
    for needle in ("libass missing", "Ollama is not reachable", "Whisper model", "Face detector", "fonts",
                   "videotoolbox"):
        assert needle in text, needle


async def test_get_capabilities_models(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tags(_url: str, timeout: float = 2.0) -> list[str]:
        return ["llama3:latest", "qwen3.5:9b"]

    monkeypatch.setattr(capmod, "ollama_models", tags)
    caps = await capmod.get_capabilities(llm_model="llama3", vision_model="llava", vision_enabled=True)
    assert caps.ollama_reachable and caps.llm.installed
    assert caps.vision is not None and not caps.vision.installed and "ollama pull llava" in caps.vision.detail
    assert any("llava" in w for w in caps.warnings)
    caps2 = await capmod.get_capabilities(vision_enabled=False)
    assert caps2.vision is None
    assert caps2.disk_free_gb > 0


async def test_ollama_models_unreachable() -> None:
    assert await capmod.ollama_models("http://127.0.0.1:9", timeout=0.5) is None
