"""Media files: source video, previews (HTTP Range via Starlette ``FileResponse``), thumbnails, exports, fonts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse

from app.api.deps import SessionDep, errors, get_clip, get_project
from app.config import get_settings
from app.core.errors import not_found
from app.core.paths import data_dir, is_within
from app.services.clips import export_basename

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
