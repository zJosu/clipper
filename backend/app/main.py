"""FastAPI application factory: lifespan (logging, DB, event bus, JobManager), middleware, error handlers, routers.

Run with ``uv run uvicorn app.main:app --port 8000``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api import assets as assets_api
from app.api import batch as batch_api
from app.api import clips, jobs, library, media, projects, sources, system, uploads, ws
from app.api import publish as publish_api
from app.api import settings as settings_api
from app.api import templates as templates_api
from app.api.system import app_version
from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.events import bus
from app.db import init_db
from app.logging_setup import ctx, setup_logging
from app.services.jobs import JobManager, set_job_manager

log = logging.getLogger(__name__)

# API-boundary overrides of the HTTP status defined in ``core/errors.py`` (none needed at the moment).
_STATUS_OVERRIDES: dict[ErrorCode, int] = {}


def error_body(code: str, message: str, *, recoverable: bool = False, details: dict | None = None) -> dict:
    return {"error": {"code": code, "message": message, "recoverable": recoverable, "details": details or {}}}


class JsonGZipMiddleware:
    """GZip for API (JSON) responses only: media files are served raw so HTTP Range keeps working."""

    def __init__(self, app: ASGIApp, minimum_size: int = 1024) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not scope.get("path", "").startswith("/api/media/"):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_request: Request, exc: AppError) -> JSONResponse:
        status = _STATUS_OVERRIDES.get(exc.code, exc.http_status)
        if status >= 500:
            log.warning("request failed", extra=ctx(code=exc.code.value, error=exc.message))
        return JSONResponse(status_code=status, content=jsonable_encoder({"error": exc.to_dict()}))

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_body(ErrorCode.VALIDATION.value, "Invalid request",
                               details={"errors": jsonable_encoder(exc.errors())}),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = ErrorCode.NOT_FOUND.value if exc.status_code == 404 else "http_error"
        return JSONResponse(status_code=exc.status_code, content=error_body(code, str(exc.detail)),
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return JSONResponse(status_code=500,
                            content=error_body(ErrorCode.INTERNAL.value, "Internal server error",
                                               details={"type": type(exc).__name__}))


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings.log_level, settings.log_json)
        init_db()
        bus.bind_loop(asyncio.get_running_loop())
        manager = JobManager()
        set_job_manager(manager)
        app.state.jobs = manager
        await manager.start()
        log.info("ClipStudio AI backend ready", extra=ctx(data_dir=str(settings.data_dir),
                                                          ffmpeg=settings.ffmpeg_bin))
        try:
            yield
        finally:
            await manager.stop()
            set_job_manager(None)

    app = FastAPI(
        title="ClipStudio AI",
        version=app_version(),
        description="Local API that turns horizontal videos into vertical short clips. "
                    "Errors use `{\"error\": {code, message, recoverable, details}}`.",
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(JsonGZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition", "Content-Range", "Accept-Ranges", "Content-Length"],
    )
    for module in (system, settings_api, sources, uploads, projects, clips, library, jobs, media, ws):
        app.include_router(module.router)
    for module in (templates_api, assets_api, publish_api):  # v2: brand templates/assets, publish texts
        app.include_router(module.router)
    app.include_router(batch_api.router)  # v2: POST /api/projects/batch
    app.include_router(sources.storyboard_media_router)  # v2: GET /api/media/storyboards/{key}/{file}
    return app


app = create_app()
