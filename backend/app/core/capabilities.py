"""Runtime capability detection: FFmpeg features, Ollama models, Whisper weights, face detector, fonts, disk."""

from __future__ import annotations

import asyncio
import logging
import re
import struct
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import httpx

from app.config import BACKEND_DIR, get_settings
from app.core.paths import data_dir, disk_free_bytes
from app.logging_setup import ctx
from app.schemas.api import Capabilities, ModelStatus

log = logging.getLogger(__name__)

GB = 1024**3
FACE_DETECTOR_PATH = BACKEND_DIR / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")
_WHISPER_WEIGHT_FILES = ("weights.safetensors", "weights.npz", "model.safetensors")


# --------------------------------------------------------------------------- FFmpeg

@dataclass(frozen=True)
class FFmpegCaps:
    path: str
    ok: bool
    version: str | None = None
    has_libass: bool = False  # `subtitles` + `ass` filters available
    has_videotoolbox: bool = False  # h264_videotoolbox encoder
    has_libx264: bool = False
    has_aac: bool = False
    filters: frozenset[str] = field(default_factory=frozenset)
    encoders: frozenset[str] = field(default_factory=frozenset)
    error: str | None = None


def _run(cmd: list[str]) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "").strip()[-300:] or f"exit {res.returncode}")
    return res.stdout


_VERSION_RE = re.compile(r"^ffmpeg version (\S+)", re.M)
# " .. subtitles         V->V       Render text subtitles..." / " V....D libx264  libx264 H.264 ..."
_FILTER_LINE_RE = re.compile(r"^\s*[TSC.]{2,3}\s+(\S+)\s+\S+->\S+", re.M)
_ENCODER_LINE_RE = re.compile(r"^\s*[VAS][F.][S.][X.][B.][D.]\s+(\S+)", re.M)


def parse_ffmpeg_version(text: str) -> str | None:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def parse_filters(text: str) -> frozenset[str]:
    return frozenset(_FILTER_LINE_RE.findall(text))


def parse_encoders(text: str) -> frozenset[str]:
    return frozenset(e for e in _ENCODER_LINE_RE.findall(text) if e != "=")


@lru_cache(maxsize=4)
def _ffmpeg_caps_for(binary: str) -> FFmpegCaps:
    try:
        version = parse_ffmpeg_version(_run([binary, "-hide_banner", "-version"]))
        filters = parse_filters(_run([binary, "-hide_banner", "-filters"]))
        encoders = parse_encoders(_run([binary, "-hide_banner", "-encoders"]))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        log.warning("ffmpeg not usable", extra=ctx(path=binary, reason=str(exc)[:300]))
        return FFmpegCaps(path=binary, ok=False, error=str(exc)[:300])
    caps = FFmpegCaps(
        path=binary,
        ok=True,
        version=version,
        has_libass={"subtitles", "ass"} <= filters,
        has_videotoolbox="h264_videotoolbox" in encoders,
        has_libx264="libx264" in encoders,
        has_aac="aac" in encoders or "aac_at" in encoders,
        filters=filters,
        encoders=encoders,
    )
    log.info("ffmpeg capabilities", extra=ctx(path=binary, version=version, libass=caps.has_libass,
                                              videotoolbox=caps.has_videotoolbox, libx264=caps.has_libx264))
    return caps


def ffmpeg_caps() -> FFmpegCaps:
    """FFmpeg features of ``settings.ffmpeg_bin`` (cached per binary path)."""
    return _ffmpeg_caps_for(get_settings().ffmpeg_bin)


def clear_ffmpeg_caps_cache() -> None:
    _ffmpeg_caps_for.cache_clear()


# --------------------------------------------------------------------------- fonts

def _decode_name(platform_id: int, encoding_id: int, raw: bytes) -> str | None:
    try:
        if platform_id in (0, 3):
            return raw.decode("utf-16-be")
        if platform_id == 1 and encoding_id == 0:
            return raw.decode("mac_roman")
    except UnicodeDecodeError:
        return None
    return None


def read_font_family(path: Path) -> str | None:
    """Family name (name ID 1, the one libass/ASS styles match) of a TrueType/OpenType font; first face of a TTC."""
    try:
        p = Path(path)
        if p.stat().st_size > 64 * 1024 * 1024:
            return None
        data = p.read_bytes()
    except OSError:
        return None
    try:
        offset = 0
        if data[:4] == b"ttcf":
            offset = struct.unpack(">I", data[12:16])[0]
        num_tables = struct.unpack(">H", data[offset + 4: offset + 6])[0]
        name_off: int | None = None
        for i in range(num_tables):
            rec = offset + 12 + i * 16
            if data[rec: rec + 4] == b"name":
                name_off = struct.unpack(">I", data[rec + 8: rec + 12])[0]
                break
        if name_off is None:
            return None
        name_off_local = name_off
        _fmt, count, string_off = struct.unpack(">HHH", data[name_off_local: name_off_local + 6])
        best: tuple[int, str] | None = None
        for i in range(count):
            rec = name_off_local + 6 + i * 12
            pid, eid, lang, nid, length, off = struct.unpack(">HHHHHH", data[rec: rec + 12])
            if nid != 1:
                continue
            start = name_off_local + string_off + off
            name = _decode_name(pid, eid, data[start: start + length])
            if not name:
                continue
            # prefer Windows English (US), then any Windows/Unicode, then Mac
            rank = 0 if (pid == 3 and lang == 0x409) else 1 if pid in (0, 3) else 2
            if best is None or rank < best[0]:
                best = (rank, name.strip())
        return best[1] if best else None
    except (struct.error, IndexError):
        return None


def list_font_families(fonts_dir: Path | None = None) -> list[str]:
    d = Path(fonts_dir or get_settings().fonts_dir)
    if not d.is_dir():
        return []
    families: set[str] = set()
    for p in sorted(d.iterdir()):
        if p.suffix.lower() in FONT_EXTENSIONS and p.is_file():
            fam = read_font_family(p)
            if fam:
                families.add(fam)
    return sorted(families)


# --------------------------------------------------------------------------- models

def model_installed(wanted: str, available: list[str]) -> bool:
    """Ollama name match tolerant of the implicit ``:latest`` tag."""
    w = wanted.strip()
    if not w:
        return False
    norm = {a if ":" in a else f"{a}:latest" for a in available}
    target = w if ":" in w else f"{w}:latest"
    return target in norm


def whisper_model_cached(repo_id: str) -> tuple[bool, str]:
    """Whether the mlx-whisper weights are already in the Hugging Face cache (no network access)."""
    path = Path(repo_id).expanduser()
    if path.is_dir():
        ok = (path / "config.json").is_file() and any((path / w).is_file() for w in _WHISPER_WEIGHT_FILES)
        return ok, str(path)
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False, "huggingface_hub not installed"
    try:
        cfg = try_to_load_from_cache(repo_id, "config.json")
        if not isinstance(cfg, str):
            return False, "not downloaded"
        for w in _WHISPER_WEIGHT_FILES:
            weights = try_to_load_from_cache(repo_id, w)
            if isinstance(weights, str) and Path(weights).is_file():
                return True, str(Path(weights).parent)
    except Exception as exc:  # invalid repo id etc.
        return False, str(exc)[:200]
    return False, "weights not downloaded"


async def ollama_models(base_url: str, timeout: float = 2.0) -> list[str] | None:
    """Installed Ollama model names, or ``None`` when Ollama is not reachable."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(base_url.rstrip("/") + "/api/tags")
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("ollama not reachable", extra=ctx(url=base_url, reason=str(exc)[:200]))
        return None
    models = payload.get("models") if isinstance(payload, dict) else None
    names: list[str] = []
    for m in models or []:
        if isinstance(m, dict):
            name = m.get("name") or m.get("model")
            if isinstance(name, str):
                names.append(name)
    return sorted(set(names))


# --------------------------------------------------------------------------- aggregate

async def get_capabilities(
    *,
    llm_model: str | None = None,
    vision_model: str | None = None,
    whisper_model: str | None = None,
    vision_enabled: bool = True,
    llm_provider: str = "ollama",
) -> Capabilities:
    """Inspect the machine. Model names default to ``Settings``; pass the user's ``AppSettings`` overrides.

    ``llm_provider="openai"``: ``llm``/``vision`` describe the OpenAI models (available to the key or not) and the
    Ollama warnings are dropped (Ollama is not needed then)."""
    s = get_settings()
    openai = llm_provider == "openai"
    if openai:
        llm_name = llm_model or s.openai_llm_model
        vision_name = (vision_model or s.openai_vision_model) if vision_enabled else None
    else:
        llm_name = llm_model or s.llm_model
        vision_name = (vision_model or s.vision_model) if vision_enabled else None
    whisper_name = whisper_model or s.whisper_model

    caps_task = asyncio.to_thread(ffmpeg_caps)
    whisper_task = asyncio.to_thread(whisper_model_cached, whisper_name)
    fonts_task = asyncio.to_thread(list_font_families, s.fonts_dir)
    caps, (whisper_ok, whisper_detail), fonts, models = await asyncio.gather(
        caps_task, whisper_task, fonts_task, ollama_models(s.ollama_url)
    )
    warnings: list[str] = []

    if not caps.ok:
        warnings.append(f"FFmpeg not usable at '{caps.path}': nothing can be imported or rendered")
    else:
        if not caps.has_libass:
            warnings.append("libass missing: subtitles cannot be burned (install Homebrew 'ffmpeg-full')")
        if not caps.has_videotoolbox and not caps.has_libx264:
            warnings.append("No H.264 encoder (h264_videotoolbox / libx264) available: exports will fail")
        elif not caps.has_videotoolbox:
            warnings.append("h264_videotoolbox unavailable: rendering falls back to the slower libx264")

    reachable = models is not None
    model_list = models or []
    openai_key = bool(s.openai_api_key and s.openai_api_key.get_secret_value().strip())
    openai_list: list[str] = []
    vision: ModelStatus | None = None
    if openai:
        openai_error = ""
        if not openai_key:
            openai_error = "No OpenAI API key: add OPENAI_API_KEY=... to the .env file and restart"
        else:
            try:
                from app.services.openai_llm import OpenAIClient

                openai_list = await OpenAIClient(timeout=8.0).list_models()
            except Exception as exc:  # AppError (bad key, no network…) → shown as a warning
                openai_error = str(getattr(exc, "message", exc))[:300]
        if openai_error:
            warnings.append(f"OpenAI: {openai_error}. AI analysis will use audiovisual signals only")
        ok = not openai_error and llm_name in openai_list
        llm = ModelStatus(name=llm_name, installed=ok,
                          detail=openai_error or ("" if ok else "Model not available to this OpenAI key"))
        if not openai_error and not ok:
            warnings.append(f"OpenAI model '{llm_name}' is not available to your API key")
        if vision_name:
            vok = not openai_error and vision_name in openai_list
            vision = ModelStatus(name=vision_name, installed=vok,
                                 detail=openai_error or ("" if vok else "Model not available to this OpenAI key"))
            if not openai_error and not vok:
                warnings.append(f"OpenAI vision model '{vision_name}' is not available: keyframe captions are disabled")
    elif not reachable:
        warnings.append(f"Ollama is not reachable at {s.ollama_url}: AI analysis will use audiovisual signals only")
        llm = ModelStatus(name=llm_name, installed=False, detail="Ollama not reachable")
    else:
        ok = model_installed(llm_name, model_list)
        llm = ModelStatus(name=llm_name, installed=ok, detail="" if ok else f"Run: ollama pull {llm_name}")
        if not ok:
            warnings.append(f"LLM model '{llm_name}' is not installed (ollama pull {llm_name})")

    if vision_name and not openai:
        if not reachable:
            vision = ModelStatus(name=vision_name, installed=False, detail="Ollama not reachable")
        else:
            ok = model_installed(vision_name, model_list)
            vision = ModelStatus(name=vision_name, installed=ok,
                                 detail="" if ok else f"Run: ollama pull {vision_name}")
            if not ok and vision_name != llm_name:
                warnings.append(f"Vision model '{vision_name}' is not installed: keyframe captions are disabled")

    whisper = ModelStatus(name=whisper_name, installed=whisper_ok,
                          detail=whisper_detail if not whisper_ok else "")
    if not whisper_ok:
        warnings.append(f"Whisper model '{whisper_name}' is not downloaded yet: it will be fetched on first use")

    face_ok = FACE_DETECTOR_PATH.is_file()
    face = ModelStatus(name=FACE_DETECTOR_PATH.name, installed=face_ok,
                       detail="" if face_ok else "Run scripts/fetch_assets.sh")
    if not face_ok:
        warnings.append("Face detector model missing: Smart Crop uses motion/saliency only")

    if not fonts:
        warnings.append(f"No subtitle fonts found in {s.fonts_dir}")

    from app.services import motion as motion_svc

    motion_ok, motion_problem = await asyncio.to_thread(motion_svc.availability)
    motion = ModelStatus(name="HyperFrames", installed=motion_ok, detail=motion_problem or "")
    if not motion_ok:
        warnings.append(f"Motion graphics unavailable: {motion_problem}")

    root = data_dir()
    free_gb = disk_free_bytes(root) / GB
    if free_gb < s.min_free_disk_gb:
        warnings.append(f"Low disk space: {free_gb:.1f} GB free (minimum {s.min_free_disk_gb:.1f} GB)")

    return Capabilities(
        motion=motion,
        ffmpeg_path=caps.path,
        ffmpeg_version=caps.version,
        ffmpeg_ok=caps.ok,
        has_libass=caps.has_libass,
        has_videotoolbox=caps.has_videotoolbox,
        has_libx264=caps.has_libx264,
        ollama_reachable=reachable,
        ollama_models=model_list,
        llm_provider="openai" if openai else "ollama",
        openai_configured=openai_key,
        openai_models=openai_list,
        llm=llm,
        vision=vision,
        whisper=whisper,
        face_detector=face,
        fonts=fonts,
        disk_free_gb=round(free_gb, 2),
        data_dir=str(root),
        warnings=warnings,
    )
