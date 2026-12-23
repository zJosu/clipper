"""Typed application errors with stable codes shared by the pipeline, the API and the UI."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_URL = "invalid_url"
    UNSUPPORTED_SOURCE = "unsupported_source"
    VIDEO_UNAVAILABLE = "video_unavailable"
    VIDEO_PRIVATE = "video_private"
    VIDEO_DRM = "video_drm"
    LOGIN_REQUIRED = "login_required"
    DOWNLOAD_NOT_AUTHORIZED = "download_not_authorized"
    LICENSE_UNVERIFIABLE = "license_unverifiable"
    RIGHTS_NOT_CONFIRMED = "rights_not_confirmed"
    DOWNLOAD_FAILED = "download_failed"
    INVALID_MEDIA = "invalid_media"
    FFMPEG_FAILED = "ffmpeg_failed"
    FFMPEG_MISSING = "ffmpeg_missing"
    NO_AUDIO_STREAM = "no_audio_stream"
    NO_VIDEO_STREAM = "no_video_stream"
    TRANSCRIPTION_FAILED = "transcription_failed"
    LLM_UNAVAILABLE = "llm_unavailable"
    MODEL_NOT_INSTALLED = "model_not_installed"
    LLM_BAD_RESPONSE = "llm_bad_response"
    MOTION_UNAVAILABLE = "motion_unavailable"
    INSUFFICIENT_DISK_SPACE = "insufficient_disk_space"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    VALIDATION = "validation_error"
    NOT_REVIEWED = "not_reviewed"
    INTERNAL = "internal_error"


_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_URL: 400,
    ErrorCode.UNSUPPORTED_SOURCE: 400,
    ErrorCode.INVALID_MEDIA: 400,
    ErrorCode.NO_VIDEO_STREAM: 400,
    ErrorCode.VALIDATION: 422,
    ErrorCode.RIGHTS_NOT_CONFIRMED: 403,
    ErrorCode.DOWNLOAD_NOT_AUTHORIZED: 403,
    ErrorCode.LICENSE_UNVERIFIABLE: 403,
    ErrorCode.NOT_REVIEWED: 409,
    ErrorCode.VIDEO_PRIVATE: 403,
    ErrorCode.VIDEO_DRM: 403,
    ErrorCode.LOGIN_REQUIRED: 403,
    ErrorCode.VIDEO_UNAVAILABLE: 404,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.INSUFFICIENT_DISK_SPACE: 507,
    ErrorCode.LLM_UNAVAILABLE: 503,
    ErrorCode.MODEL_NOT_INSTALLED: 503,
    ErrorCode.MOTION_UNAVAILABLE: 503,
    ErrorCode.FFMPEG_MISSING: 503,
}


class AppError(Exception):
    """Base error. ``recoverable`` tells the UI whether a retry / alternative path makes sense."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        recoverable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recoverable = recoverable
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return _HTTP_STATUS.get(self.code, 500)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "recoverable": self.recoverable,
            "details": self.details,
        }


class CancelledError(AppError):
    def __init__(self, message: str = "Operation cancelled by the user") -> None:
        super().__init__(ErrorCode.CANCELLED, message, recoverable=True)


class FFmpegError(AppError):
    def __init__(self, message: str, *, stderr_tail: str = "", cmd: list[str] | None = None) -> None:
        super().__init__(
            ErrorCode.FFMPEG_FAILED,
            message,
            recoverable=True,
            details={"stderr": stderr_tail[-4000:], "cmd": " ".join(cmd or [])[:4000]},
        )


def not_found(what: str, ident: str) -> AppError:
    return AppError(ErrorCode.NOT_FOUND, f"{what} '{ident}' not found")
