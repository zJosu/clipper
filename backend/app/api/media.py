"""Media files: source video, previews (HTTP Range via Starlette ``FileResponse``), thumbnails, exports, fonts, and the
motion graphics template played live by the editor."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, HTMLResponse

from app.api.deps import SessionDep, errors, get_clip, get_project
from app.config import get_settings
from app.core.errors import not_found
from app.core.paths import data_dir, is_within
from app.schemas.composition import FillerSpec
from app.services.clips import export_basename, svc

router = APIRouter(prefix="/api/media", tags=["media"])

MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
VIDEO_RESPONSES: dict[int | str, dict[str, Any]] = {200: {"content": {"video/mp4": {}}, "description": "Video (supports HTTP Range → 206)"},
                   206: {"description": "Partial content"}, **errors(404)}
IMAGE_RESPONSES: dict[int | str, dict[str, Any]] = {200: {"content": {"image/jpeg": {}}, "description": "JPEG image"}, **errors(404)}


def _serve(path_str: str | None, what: str, ident: str, *, root: Path | None = None,
           download_name: str | None = None, cache: str = "no-cache") -> FileResponse:
    if not path_str:
        raise not_found(what, ident)
    path = Path(path_str)
    if not is_within(path, root or data_dir()) or not path.is_file():
        raise not_found(what, ident)
    media_type = MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    headers = {"Cache-Control": cache}
    if download_name:
        return FileResponse(path, media_type=media_type, filename=download_name, headers=headers,
                            content_disposition_type="attachment")
    return FileResponse(path, media_type=media_type, headers=headers)


@router.get("/projects/{project_id}/source", response_class=FileResponse, responses=VIDEO_RESPONSES)
async def project_source(project_id: str, session: SessionDep) -> FileResponse:
    """Imported source video (HTTP Range)."""
    project = get_project(session, project_id)
    return _serve(project.media_path, "Source video of project", project_id)


@router.get("/projects/{project_id}/thumbnail", response_class=FileResponse, responses=IMAGE_RESPONSES)
async def project_thumbnail(project_id: str, session: SessionDep) -> FileResponse:
    """Source thumbnail."""
    project = get_project(session, project_id)
    return _serve(project.thumbnail_path, "Thumbnail of project", project_id)


@router.get("/clips/{clip_id}/preview", response_class=FileResponse, responses=VIDEO_RESPONSES)
async def clip_preview(clip_id: str, session: SessionDep) -> FileResponse:
    """Vertical preview MP4 (HTTP Range)."""
    clip = get_clip(session, clip_id)
    return _serve(clip.preview_path, "Preview of clip", clip_id)


@router.get("/clips/{clip_id}/thumbnail", response_class=FileResponse, responses=IMAGE_RESPONSES)
async def clip_thumbnail(clip_id: str, session: SessionDep) -> FileResponse:
    """Clip thumbnail."""
    clip = get_clip(session, clip_id)
    return _serve(clip.thumbnail_path, "Thumbnail of clip", clip_id)


@router.get("/clips/{clip_id}/export", response_class=FileResponse, responses=VIDEO_RESPONSES)
async def clip_export(clip_id: str, session: SessionDep) -> FileResponse:
    """Exported MP4 as a download (``Content-Disposition: attachment``)."""
    clip = get_clip(session, clip_id)
    suffix = Path(clip.export_path).suffix if clip.export_path else ".mp4"
    return _serve(clip.export_path, "Export of clip", clip_id, download_name=f"{export_basename(clip)}{suffix}")


@router.get("/fonts/{file}", response_class=FileResponse, responses={200: {"content": {"font/ttf": {}}},
                                                                     **errors(404)})
async def font_file(file: str) -> FileResponse:
    """Bundled font file (for ``@font-face``)."""
    root = get_settings().fonts_dir
    return _serve(str(root / Path(file).name), "Font", file, root=root, cache="public, max-age=604800")


@router.get("/fillers/{kind}/{ref}", response_class=FileResponse, responses=VIDEO_RESPONSES)
async def filler_media(kind: Literal["builtin", "asset", "project"], ref: str, session: SessionDep) -> FileResponse:
    """Split-screen filler video (HTTP Range). Built-in loops are generated on first request (~10 s)."""
    fillers = svc("fillers")
    spec = FillerSpec(kind=kind, ref=ref)
    if kind == "builtin":
        path = await asyncio.to_thread(fillers.ensure_builtin, ref)
    else:
        path = fillers.resolve(spec, session)
    return _serve(str(path), "Filler video", f"{kind}/{ref}", cache="max-age=3600")


# --------------------------------------------------------------------------- motion graphics template (editor)
@router.get("/motion/index.html", response_class=HTMLResponse, responses=errors(404))
async def motion_template(w: int = Query(default=1080, ge=16, le=4096),
                          h: int = Query(default=1920, ge=16, le=4096)) -> HTMLResponse:
    """The HyperFrames composition of the motion graphics layer in editor mode (``?editor=1``): the clip editor
    embeds it in an iframe and drives it with ``postMessage`` (``spec`` / ``seek``), so the live preview runs the
    same animation the render does."""
    motion = svc("motion")
    if not motion.template_file().is_file():
        raise not_found("Motion template", "index.html")
    html = await asyncio.to_thread(motion.editor_template_html, w, h)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@router.get("/motion/gsap.min.js", responses=errors(404))
async def motion_gsap() -> FileResponse:
    """GSAP runtime of the motion template (from the motion/ Node package)."""
    path = svc("motion").gsap_file()
    if not path.is_file():
        raise not_found("GSAP runtime", "gsap.min.js")
    return FileResponse(path, media_type="text/javascript", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/motion/fonts/{file}", response_class=FileResponse, responses=errors(404))
async def motion_font(file: str) -> FileResponse:
    """Fonts of the motion template (only the ones it uses)."""
    path = svc("motion").font_file(Path(file).name)
    if path is None:
        raise not_found("Font", file)
    root = get_settings().fonts_dir
    return _serve(str(path), "Font", file, root=root, cache="public, max-age=604800")
