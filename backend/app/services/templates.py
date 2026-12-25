"""Brand templates: CRUD over ``BrandTemplateRow`` and :func:`apply_template` (ARCHITECTURE §16.6).

Default template: at most one row has ``is_default``; ``AppSettings.default_template_id`` is kept in sync on every
write here. When the two disagree (the settings were saved through ``PUT /api/settings``), an existing template
referenced by the settings wins.

Deleting a template clears every reference to it (``Clip.template_id``, ``Project.settings.template_id``,
``AppSettings.default_template_id``); nothing else of the clips changes.

:func:`apply_template` updates a clip in place (the caller commits):

* ``subtitle_style`` ← template; the track is rebuilt from the transcript only when the cue grouping changes
  (``max_words_per_cue`` / ``max_chars_per_line``), it was not edited by the user and the clip is a single
  segment (multi-segment tracks are kept: they were remapped by the editor); a rebuilt track is re-translated
  in the background when the project has another subtitle language;
* hook overlay: existing AI/template hooks are restyled (style, animation, duration); when the clip has no hook
  at all, one is created from ``hook_text`` or the shortened clip title (no LLM call here). User hooks are kept;
* reframe method (when the template sets one and it differs): re-planned with ``reframing.plan_reframe`` per
  segment (keyframes shifted to output time, hard cut at each boundary). This needs the cached ``VisualSignals``
  of the project (``visual.<hash>.json`` written by the ``scenes`` stage); without them SMART/SPLIT degrade to
  the reframer's own fallbacks (centered / halves);
* default transition on every cut (segments 2..n);
* zooms: when ``template.auto_zoom`` and the clip has no user zooms, AI zooms are replaced by
  :func:`app.services.autoedit.suggest_zooms` (needs the cached transcript / audio signals / visual signals);
* ``template_id`` ← template. Watermark / intro / outro are resolved from ``template_id`` at render time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

from app.core.errors import AppError, ErrorCode, not_found
from app.logging_setup import ctx
from app.models.tables import Asset, BrandTemplateRow, Clip, Project, utcnow
from app.schemas.analysis import AudioSignals, Transcript, VisualSignals, Word
from app.schemas.api import TemplateWrite
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.composition import (
    BrandTemplate,
    BrandTemplateRead,
    Bumper,
    ClipSegment,
    TextOverlay,
    Watermark,
    ZoomEvent,
)
from app.schemas.editing import CropKeyframe, ExportSettings, ReframePlan, SubtitleStyle, SubtitleTrack
from app.schemas.media import MediaInfo
from app.services import autoedit
from app.services.clips import (
    SpeakersFor,
    clip_segments,
    effective_config,
    ensure_subtitle_track,
    get_app_settings,
    load_audio_signals,
    load_transcript,
    load_visual,
    needs_translation,
    project_cache,
    project_settings,
    project_speakers,
    save_app_settings,
    svc,
)

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)

MAX_OVERLAYS = 40


def _parse[M: BaseModel](model: type[M], raw: Any) -> M | None:
    if raw is None:
        return None
    try:
        return model.model_validate(raw)
    except ValidationError:
        return None


def _parse_list[M: BaseModel](model: type[M], raw: Any) -> list[M]:
    return [p for item in raw or [] if (p := _parse(model, item)) is not None]


# --------------------------------------------------------------------------- CRUD
def default_template_id(session: Session) -> str | None:
    app = get_app_settings(session)
    if app.default_template_id and session.get(BrandTemplateRow, app.default_template_id) is not None:
        return app.default_template_id
    row = session.exec(select(BrandTemplateRow).where(col(BrandTemplateRow.is_default).is_(True))).first()
    return row.id if row else None


def template_to_read(row: BrandTemplateRow, default_id: str | None) -> BrandTemplateRead:
    data = dict(row.data or {})
    data["name"] = row.name
    try:
        tpl = BrandTemplate.model_validate(data)
    except ValidationError as exc:  # stored by an older version: keep it usable with defaults
        log.warning("invalid stored template", extra=ctx(template_id=row.id, error=str(exc)[:300]))
        tpl = BrandTemplate(name=row.name)
    return BrandTemplateRead(**tpl.model_dump(), id=row.id, is_default=row.id == default_id)


def list_templates(session: Session) -> list[BrandTemplateRead]:
    rows = session.exec(select(BrandTemplateRow).order_by(col(BrandTemplateRow.created_at))).all()
    default_id = default_template_id(session)
    return [template_to_read(r, default_id) for r in rows]


def get_template_row(session: Session, template_id: str) -> BrandTemplateRow:
    row = session.get(BrandTemplateRow, template_id)
    if row is None:
        raise not_found("Template", template_id)
    return row


def read_template(session: Session, template_id: str) -> BrandTemplateRead:
    return template_to_read(get_template_row(session, template_id), default_template_id(session))


def validate_template_assets(session: Session, tpl: BrandTemplate) -> None:
    """Watermark must reference an uploaded image; intro/outro an uploaded image or video."""
    refs: list[tuple[str, str, tuple[str, ...]]] = []
    if tpl.watermark is not None:
        refs.append(("watermark", tpl.watermark.asset_id, ("image",)))
    if tpl.intro is not None:
        refs.append(("intro", tpl.intro.asset_id, ("image", "video")))
    if tpl.outro is not None:
        refs.append(("outro", tpl.outro.asset_id, ("image", "video")))
    for field_name, asset_id, kinds in refs:
        asset = session.get(Asset, asset_id)
        if asset is None:
            raise AppError(ErrorCode.VALIDATION, f"The {field_name} asset '{asset_id}' does not exist",
                           details={"field": field_name, "asset_id": asset_id})
        if asset.kind not in kinds:
            raise AppError(ErrorCode.VALIDATION,
                           f"The {field_name} must be {' or '.join(kinds)} (asset '{asset.filename}' is a "
                           f"{asset.kind})", details={"field": field_name, "asset_id": asset_id})


def _set_default(session: Session, template_id: str | None) -> None:
    """Make ``template_id`` the only default (``None`` → no default) and sync ``AppSettings``."""
    for row in session.exec(select(BrandTemplateRow).where(col(BrandTemplateRow.is_default).is_(True))).all():
        if row.id != template_id:
            row.is_default = False
            session.add(row)
    if template_id is not None:
        target = session.get(BrandTemplateRow, template_id)
        if target is not None and not target.is_default:
            target.is_default = True
            session.add(target)
    session.commit()
    app = get_app_settings(session)
    if app.default_template_id != template_id:
        save_app_settings(session, app.model_copy(update={"default_template_id": template_id}))


def _template_data(body: TemplateWrite) -> tuple[BrandTemplate, dict[str, Any]]:
    tpl = BrandTemplate.model_validate(body.model_dump(exclude={"is_default"}))
    return tpl, tpl.model_dump(mode="json")


def create_template(session: Session, body: TemplateWrite) -> BrandTemplateRead:
    tpl, data = _template_data(body)
    validate_template_assets(session, tpl)
    row = BrandTemplateRow(name=tpl.name, data=data, is_default=False)
    session.add(row)
    session.commit()
    session.refresh(row)
    if body.is_default:
        _set_default(session, row.id)
    log.info("template created", extra=ctx(template_id=row.id, name=row.name))
    return read_template(session, row.id)


def update_template(session: Session, template_id: str, body: TemplateWrite) -> BrandTemplateRead:
    row = get_template_row(session, template_id)
    tpl, data = _template_data(body)
    validate_template_assets(session, tpl)
    was_default = default_template_id(session) == template_id
    row.name = tpl.name
    row.data = data
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    if body.is_default and not was_default:
        _set_default(session, template_id)
    elif not body.is_default and was_default:
        _set_default(session, None)
    return read_template(session, template_id)


def delete_template(session: Session, template_id: str) -> list[str]:
    """Delete a template and clear its references. Returns the ids of the clips that referenced it."""
    row = get_template_row(session, template_id)
    clips = session.exec(select(Clip).where(Clip.template_id == template_id)).all()
    for clip in clips:
        clip.template_id = None
        clip.updated_at = utcnow()
        session.add(clip)
    for project in session.exec(select(Project)).all():
        settings = dict(project.settings or {})
        if settings.get("template_id") == template_id:
            settings["template_id"] = None
            project.settings = settings
            session.add(project)
    session.delete(row)
    session.commit()
    app = get_app_settings(session)
    if app.default_template_id == template_id:
        save_app_settings(session, app.model_copy(update={"default_template_id": None}))
    log.info("template deleted", extra=ctx(template_id=template_id, cleared_clips=len(clips)))
    return [c.id for c in clips]


def templates_using_asset(session: Session, asset_id: str) -> list[str]:
    """Names of the templates whose watermark / intro / outro reference ``asset_id``."""
    names: list[str] = []
    for row in session.exec(select(BrandTemplateRow)).all():
        data = row.data or {}
        for key in ("watermark", "intro", "outro"):
            ref = data.get(key)
            if isinstance(ref, dict) and ref.get("asset_id") == asset_id:
                names.append(row.name)
                break
    return names


def template_for_new_clips(session: Session, template_id: str | None) -> BrandTemplateRead | None:
    """Template applied to new clips (pipeline, manual clips): ``template_id`` (the project's
    ``settings.template_id``) when it still exists, else the app's default template, else ``None``."""
    for tid in (template_id, default_template_id(session)):
        if tid and session.get(BrandTemplateRow, tid) is not None:
            return read_template(session, tid)
    return None


def respect_automation_settings(clip: Clip, settings: Any) -> None:
    """After :func:`apply_template` on a NEW clip: the project's ``auto_hook`` / ``auto_zoom`` switches win over
    the template (no hook created from the title when hooks are off, no AI zooms when zooms are off)."""
    if not getattr(settings, "auto_hook", True):
        overlays = _parse_list(TextOverlay, clip.overlays)
        clip.overlays = [o.model_dump(mode="json") for o in overlays
                         if not (o.kind == "hook" and o.origin in ("ai", "template"))]
    if not getattr(settings, "auto_zoom", True):
        clip.zooms = [z.model_dump(mode="json") for z in _parse_list(ZoomEvent, clip.zooms) if z.origin == "user"]


# --------------------------------------------------------------------------- render-time brand assets
@dataclass(frozen=True)
class BrandAsset:
    path: str
    kind: str  # "image" | "video"
    duration: float | None  # videos: their own length; images: None


@dataclass(frozen=True)
class BrandAssets:
    """What a render needs from a clip's template: watermark settings + file, intro / outro files."""

    watermark: Watermark | None = None
    watermark_file: BrandAsset | None = None
    intro: Bumper | None = None
    intro_file: BrandAsset | None = None
    outro: Bumper | None = None
    outro_file: BrandAsset | None = None


def _asset_file(session: Session, asset_id: str) -> BrandAsset | None:
    asset = session.get(Asset, asset_id)
    if asset is None or not Path(asset.path).is_file():
        return None
    return BrandAsset(path=asset.path, kind=asset.kind, duration=asset.duration)


def brand_assets_for(session: Session, template_id: str | None) -> BrandAssets:
    """Resolve the watermark / intro / outro of ``template_id`` to files (missing template / files → omitted).

    For the render spec: ``watermark_path`` = ``watermark_file.path`` (+ position / scale / opacity / margin from
    ``watermark``); bumper duration = ``Bumper.duration`` for images, the video's own length (capped by the
    renderer) for videos.
    """
    if not template_id:
        return BrandAssets()
    row = session.get(BrandTemplateRow, template_id)
    if row is None:
        return BrandAssets()
    tpl = template_to_read(row, None)
    wm = _asset_file(session, tpl.watermark.asset_id) if tpl.watermark else None
    intro = _asset_file(session, tpl.intro.asset_id) if tpl.intro else None
    outro = _asset_file(session, tpl.outro.asset_id) if tpl.outro else None
    return BrandAssets(
        watermark=tpl.watermark if wm else None, watermark_file=wm,
        intro=tpl.intro if intro else None, intro_file=intro,
        outro=tpl.outro if outro else None, outro_file=outro,
    )


# --------------------------------------------------------------------------- project signals (cache)
@dataclass
class ProjectSignals:
    """Cached analysis artifacts a template / zoom suggestion needs (any of them may be missing)."""

    info: MediaInfo | None
    transcript: Transcript | None
    audio: AudioSignals | None
    visual: VisualSignals | None
    cache_root: Path | None

    @property
    def words(self) -> list[Word]:
        if self.transcript is None:
            return []
        return [w for seg in self.transcript.segments for w in seg.words]


def load_project_signals(session: Session, project: Project) -> ProjectSignals:
    cache = project_cache(project)
    return ProjectSignals(
        info=_parse(MediaInfo, project.media_info),
        transcript=load_transcript(project, effective_config(session).whisper_model),
        audio=load_audio_signals(project),
        visual=load_visual(project),
        cache_root=cache.root if cache else None,
    )


def clip_aspect(clip: Clip, project: Project) -> AspectRatio:
    if clip.export_settings:
        es = _parse(ExportSettings, clip.export_settings)
        if es is not None:
            return es.aspect_ratio
    return project_settings(project).aspect_ratio


def zoom_suggestions(clip: Clip, project: Project, signals: ProjectSignals,
                     reframe: ReframePlan | None = None) -> list[ZoomEvent]:
    """AI zoom suggestions for a clip from the project's cached signals (nothing is saved)."""
    segments = clip_segments(clip)
    hook_line = autoedit.hook_line_from_analysis(signals.cache_root, clip.start, clip.end)
    info = signals.info
    return autoedit.suggest_zooms(
        segments,
        signals.words,
        signals.audio,
        signals.visual,
        reframe=reframe or _parse(ReframePlan, clip.reframe or {}) or ReframePlan(),
        src_w=info.width if info else 0,
        src_h=info.height if info else 0,
        aspect=clip_aspect(clip, project),
        hook_line=hook_line,
    )


# --------------------------------------------------------------------------- apply
def output_duration(segments: list[ClipSegment]) -> float:
    return sum(s.end - s.start for s in segments)


def replan_reframe(
    method: ReframeMethod,
    segments: list[ClipSegment],
    visual: VisualSignals | None,
    info: MediaInfo,
    aspect: AspectRatio,
    zoom: float,
    speakers_for: SpeakersFor | None = None,
) -> ReframePlan:
    """``plan_reframe`` for a (possibly multi-segment) clip; keyframes in output time with hard cuts.
    ``speakers_for`` gives the active-speaker analysis of a source range (Smart Crop of conversations)."""
    reframing = svc("reframing")
    if method in (ReframeMethod.SPLIT, ReframeMethod.FIT, ReframeMethod.CENTER, ReframeMethod.MANUAL):
        longest = max(segments, key=lambda s: s.end - s.start)
        plan: ReframePlan = reframing.plan_reframe(method, longest.start, longest.end, visual, info.width,
                                                   info.height, aspect)
        return plan.model_copy(update={"zoom": zoom})
    keyframes: list[CropKeyframe] = []
    first: ReframePlan | None = None
    offset = 0.0
    for seg in segments:
        p: ReframePlan = reframing.plan_reframe(
            method, seg.start, seg.end, visual, info.width, info.height, aspect,
            speakers=speakers_for(seg.start, seg.end) if speakers_for else None)
        first = first or p
        kfs = sorted(p.keyframes, key=lambda k: k.t) or [CropKeyframe(t=0, x=0.5, y=0.5)]
        if keyframes:
            # hold the previous framing until the cut, then jump (no pan across a cut)
            prev = keyframes[-1]
            hold_t = round(offset - 0.001, 3)
            if hold_t > prev.t:
                keyframes.append(CropKeyframe(t=hold_t, x=prev.x, y=prev.y))
        seg_len = seg.end - seg.start
        keyframes.extend(CropKeyframe(t=round(offset + min(k.t, seg_len), 3), x=k.x, y=k.y) for k in kfs)
        offset += seg_len
    assert first is not None
    return first.model_copy(update={"keyframes": keyframes, "zoom": zoom})


@dataclass
class ApplyResult:
    needs_translation: bool = False


def apply_template(
    template: BrandTemplate,
    clip: Clip,
    project: Project,
    *,
    template_id: str | None,
    signals: ProjectSignals | None = None,
    hook_text: str | None = None,
    session: Session | None = None,
) -> ApplyResult:
    """Apply ``template`` to ``clip`` in place (see the module docstring). The caller commits."""
    result = ApplyResult()
    if signals is None:
        if session is None:
            raise AppError(ErrorCode.INTERNAL, "apply_template needs the project signals or a session")
        signals = load_project_signals(session, project)
    segments = clip_segments(clip)
    total = output_duration(segments)

    # ---- subtitles
    new_style = template.subtitle_style.model_dump(mode="json")
    if new_style != (clip.subtitle_style or {}):
        old_style = _parse(SubtitleStyle, clip.subtitle_style or {}) or SubtitleStyle()
        clip.subtitle_style = new_style
        track = _parse(SubtitleTrack, clip.subtitle_track)
        # cue grouping depends only on these two fields: other style changes never rebuild (nor re-translate)
        regroup = (old_style.max_words_per_cue, old_style.max_chars_per_line) != (
            template.subtitle_style.max_words_per_cue, template.subtitle_style.max_chars_per_line)
        if regroup and len(segments) == 1 and (track is None or not track.edited):
            rebuilt = ensure_subtitle_track(clip, project, transcript=signals.transcript)
            result.needs_translation = needs_translation(rebuilt, project_settings(project).subtitle_language)

    # ---- hook overlay
    overlays = _parse_list(TextOverlay, clip.overlays)
    restyled = False
    out: list[TextOverlay] = []
    for ov in overlays:
        if ov.kind == "hook" and ov.origin in ("ai", "template"):
            end = min(total, ov.start + template.hook_duration) if total > 0 else ov.start + template.hook_duration
            if end - ov.start < 0.2:
                end = ov.start + 0.2
            ov = ov.model_copy(update={"style": template.hook_style.model_copy(),
                                       "animation": template.hook_animation, "end": round(end, 3)})
            restyled = True
        out.append(ov)
    has_hook = any(ov.kind == "hook" for ov in out)
    if not restyled and not has_hook and len(out) < MAX_OVERLAYS:
        text = autoedit.clean_hook(hook_text or "") or autoedit.shorten_title(clip.title)
        if text:
            out.insert(0, autoedit.build_hook_overlay(
                text, clip_duration=total, duration=template.hook_duration, style=template.hook_style.model_copy(),
                animation=template.hook_animation, origin="template"))
    clip.overlays = [ov.model_dump(mode="json") for ov in out]

    # ---- reframe
    current = _parse(ReframePlan, clip.reframe or {}) or ReframePlan()
    plan = current
    if template.reframe_method is not None and template.reframe_method != current.method:
        if signals.info is None:
            raise AppError(ErrorCode.CONFLICT, "The source video has not been imported yet", recoverable=True)
        aspect = clip_aspect(clip, project)
        plan = replan_reframe(template.reframe_method, segments, signals.visual, signals.info, aspect, current.zoom,
                              project_speakers(project, template.reframe_method, aspect, signals.visual))
        clip.reframe = plan.model_dump(mode="json")

    # ---- transitions on cuts
    if len(segments) > 1:
        segments = [segments[0]] + [s.model_copy(update={"transition_in": template.default_transition.model_copy()})
                                    for s in segments[1:]]
        clip.segments = [s.model_dump(mode="json") for s in segments]

    # ---- zooms
    zooms = _parse_list(ZoomEvent, clip.zooms)
    if template.auto_zoom and not any(z.origin == "user" for z in zooms):
        clip.zooms = [z.model_dump(mode="json") for z in zoom_suggestions(clip, project, signals, plan)]

    clip.template_id = template_id
    clip.updated_at = utcnow()
    log.info("template applied", extra=ctx(clip_id=clip.id, template_id=template_id))
    return result
