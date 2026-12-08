"""Brand templates: CRUD and application to clips (ARCHITECTURE §16.8)."""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.clips import schedule_translation
from app.api.deps import JobsDep, SessionDep, errors, get_clip, get_project
from app.models.tables import Project
from app.schemas.api import ApplyTemplateRequest, ClipRead, TemplateWrite
from app.schemas.composition import BrandTemplateRead
from app.services import templates as svc_templates
from app.services.clips import clip_to_read, publish_clip

router = APIRouter(prefix="/api/templates", tags=["templates"])


@router.get("", response_model=list[BrandTemplateRead])
async def list_templates(session: SessionDep) -> list[BrandTemplateRead]:
    """All brand templates (oldest first). ``is_default`` marks the default one (at most one)."""
    return svc_templates.list_templates(session)


@router.post("", response_model=BrandTemplateRead, status_code=201, responses=errors(422))
async def create_template(body: TemplateWrite, session: SessionDep) -> BrandTemplateRead:
    """Create a template. Watermark must reference an uploaded image asset; intro/outro an image or video
    asset (422 otherwise). ``is_default: true`` makes it the only default template."""
    return svc_templates.create_template(session, body)


@router.post("/apply", response_model=list[ClipRead], responses=errors(404, 409, 422))
async def apply_template(body: ApplyTemplateRequest, session: SessionDep, jobs: JobsDep) -> list[ClipRead]:
    """Apply a template to clips: subtitle style, hook overlay style (creating one from the clip title when the
    clip has no hook), reframe method, transition on every cut and AI zooms (when ``auto_zoom`` and the clip has
    no user zooms). Previews become stale; render them with ``POST /clips/{id}/preview``."""
    template = svc_templates.read_template(session, body.template_id)
    ids = list(dict.fromkeys(body.clip_ids))
    clips = [get_clip(session, cid) for cid in ids]  # 404 before changing anything
    projects: dict[str, Project] = {}
    signals: dict[str, svc_templates.ProjectSignals] = {}
    translate: list[str] = []
    for clip in clips:
        if clip.project_id not in projects:
            projects[clip.project_id] = get_project(session, clip.project_id)
            signals[clip.project_id] = svc_templates.load_project_signals(session, projects[clip.project_id])
        outcome = svc_templates.apply_template(template, clip, projects[clip.project_id], template_id=template.id,
                                               signals=signals[clip.project_id])
        session.add(clip)
        if outcome.needs_translation:
            translate.append(clip.id)
    session.commit()
    out: list[ClipRead] = []
    for clip in clips:
        session.refresh(clip)
        project = projects[clip.project_id]
        publish_clip(clip, project)
        out.append(clip_to_read(clip, project))
    for clip_id in translate:
        schedule_translation(clip_id, jobs)
    return out


@router.get("/{template_id}", response_model=BrandTemplateRead, responses=errors(404))
async def read_template(template_id: str, session: SessionDep) -> BrandTemplateRead:
    """One template."""
    return svc_templates.read_template(session, template_id)


@router.put("/{template_id}", response_model=BrandTemplateRead, responses=errors(404, 422))
async def update_template(template_id: str, body: TemplateWrite, session: SessionDep) -> BrandTemplateRead:
    """Replace a template (clips that use it are not re-applied automatically)."""
    return svc_templates.update_template(session, template_id, body)


@router.delete("/{template_id}", status_code=204, response_class=Response, responses=errors(404))
async def delete_template(template_id: str, session: SessionDep) -> Response:
    """Delete a template. References from clips, project settings and app settings are cleared."""
    cleared = svc_templates.delete_template(session, template_id)
    for clip_id in cleared:
        clip = get_clip(session, clip_id)
        publish_clip(clip, session.get(Project, clip.project_id))
    return Response(status_code=204)
