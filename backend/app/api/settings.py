"""App-wide default settings (persisted in the ``app_settings`` table)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, errors
from app.schemas.settings import AppSettings
from app.services.clips import get_app_settings, save_app_settings

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("", response_model=AppSettings)
async def read_settings(session: SessionDep) -> AppSettings:
    """Current defaults (generation settings, model overrides, encoder preference, auto-resume)."""
    return get_app_settings(session)


@router.put("", response_model=AppSettings, responses=errors(422))
async def update_settings(body: AppSettings, session: SessionDep) -> AppSettings:
    """Replace the defaults. Applies to new projects / jobs."""
    return save_app_settings(session, body)
