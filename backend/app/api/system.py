"""System endpoints: health, capabilities, content types, subtitle presets and fonts."""

from __future__ import annotations

import asyncio
import re
from importlib.metadata import PackageNotFoundError, version
from typing import Literal

from fastapi import APIRouter

from app.api.deps import SessionDep, errors
from app.config import get_settings
from app.db import session_scope
from app.schemas.api import Capabilities, ContentTypeOption
from app.schemas.common import Model
from app.schemas.composition import FillerOption
from app.schemas.editing import SubtitleStyle
from app.schemas.settings import CONTENT_TYPES
from app.services.clips import get_app_settings, svc

router = APIRouter(prefix="/api")

FONT_EXTENSIONS = {".ttf", ".otf", ".woff", ".woff2"}
_WEIGHTS = {
    "thin": 100, "hairline": 100, "extralight": 200, "ultralight": 200, "light": 300, "regular": 400,
    "normal": 400, "book": 400, "medium": 500, "semibold": 600, "demibold": 600, "bold": 700,
    "extrabold": 800, "ultrabold": 800, "black": 900, "heavy": 900,
}


class HealthResponse(Model):
    status: Literal["ok"] = "ok"
    version: str


class FontInfo(Model):
    family: str  # CSS font-family name
    file: str
    url: str  # /api/media/fonts/<file>
    weight: str  # "400" or a variable range "100 900"
    style: Literal["normal", "italic"] = "normal"


def app_version() -> str:
    try:
        return version("clipper-backend")
    except PackageNotFoundError:
        return "0.1.0"


def parse_font_filename(filename: str) -> FontInfo:
    """``Montserrat[wght].ttf`` → variable 100–900; ``Poppins-ExtraBold.ttf`` → Poppins 800; ``BebasNeue`` → Bebas Neue."""
    stem = filename.rsplit(".", 1)[0]
    axes = ""
    m = re.match(r"^(.*?)\[(.*?)\]$", stem)
    if m:
        stem, axes = m.group(1), m.group(2)
    family_raw, _, variant = stem.partition("-")
    variant_l = variant.lower()
    style: Literal["normal", "italic"] = "italic" if "italic" in variant_l else "normal"
    variant_l = variant_l.replace("italic", "")
    weight = "100 900" if "wght" in axes.split(",") else str(_WEIGHTS.get(variant_l, 400))
    family = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", family_raw).strip() or family_raw
    return FontInfo(family=family, file=filename, url=f"/api/media/fonts/{filename}", weight=weight, style=style)


@router.get("/system/health", response_model=HealthResponse, tags=["system"])
async def health() -> HealthResponse:
    """Liveness probe."""
    return HealthResponse(version=app_version())


@router.get("/system/capabilities", response_model=Capabilities, tags=["system"], responses=errors(503))
async def capabilities(session: SessionDep) -> Capabilities:
    """FFmpeg (encoders, libass), AI provider (Ollama or OpenAI) models, Whisper model, face detector, fonts and free disk space."""
    app = get_app_settings(session)
    provider = app.llm_provider or get_settings().llm_provider
    openai = provider == "openai"
    caps: Capabilities = await svc("capabilities").get_capabilities(
        llm_model=app.openai_llm_model if openai else app.llm_model,
        vision_model=app.openai_vision_model if openai else app.vision_model,
        whisper_model=app.whisper_model,
        vision_enabled=app.vision_enabled,
        llm_provider=provider,
    )
    return caps


@router.get("/fillers", response_model=list[FillerOption], tags=["meta"])
async def list_fillers(exclude_project: str | None = None) -> list[FillerOption]:
    """Videos available for the split-screen format: built-in satisfying loops, uploaded videos and the imported
    videos of other projects (e.g. gameplay). ``exclude_project`` hides the project being edited."""
    options: list[FillerOption] = await asyncio.to_thread(_filler_options, exclude_project)
    return options


def _filler_options(exclude_project: str | None) -> list[FillerOption]:
    with session_scope() as s:
        result: list[FillerOption] = svc("fillers").list_options(s, exclude_project)
        return result


@router.get("/meta/content-types", response_model=list[ContentTypeOption], tags=["meta"])
async def content_types() -> list[ContentTypeOption]:
    """Content categories the user can ask the AI to prioritise."""
    return [ContentTypeOption(id=i, label=label) for i, label in CONTENT_TYPES]


@router.get("/subtitles/presets", response_model=dict[str, SubtitleStyle], tags=["meta"])
async def subtitle_presets() -> dict[str, SubtitleStyle]:
    """Built-in subtitle style presets."""
    presets: dict[str, SubtitleStyle] = dict(svc("subtitles").PRESETS)
    return presets


@router.get("/fonts", response_model=list[FontInfo], tags=["meta"])
async def fonts() -> list[FontInfo]:
    """Fonts bundled with the backend (same files libass uses), for ``@font-face`` in the web editor."""
    d = get_settings().fonts_dir
    if not d.is_dir():
        return []
    files = sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix.lower() in FONT_EXTENSIONS)
    return [parse_font_filename(f) for f in files]
