"""services/clips.py helpers: conversions, render spec / preview_stale, cache fingerprints, fonts parsing."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from app.api.system import parse_font_filename
from app.db import session_scope
from app.models.tables import Clip, Job, Project
from app.schemas.analysis import Transcript
from app.schemas.editing import ExportSettings, SubtitleCue, SubtitleTrack
from app.schemas.media import MediaInfo
from app.schemas.settings import GenerationSettings
from app.services.clips import (
    analysis_params,
    build_render_spec,
    clip_dir_path,
    clip_to_read,
    effective_config,
    ensure_subtitle_track,
    job_to_read,
    needs_translation,
    preview_is_stale,
    svc,
    vision_frame_budget,
    vision_params,
)

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

pytestmark = pytest.mark.usefixtures("app_env")


def make_project_and_clip(tmp: Path) -> tuple[Project, Clip]:
    media = tmp / "source.mp4"
    media.write_bytes(b"x")
    info = MediaInfo(path=str(media), duration=60, size_bytes=1, format_name="mp4", width=1280, height=720,
                     fps=50.0, has_audio=True)
    project = Project(source_type="local", title="P", media_path=str(media), media_info=info.model_dump(),
                      settings=GenerationSettings().model_dump(mode="json"))
    track = SubtitleTrack(language="en", cues=[SubtitleCue(id=0, start=0, end=1, text="hi")])
    clip = Clip(project_id=project.id, start=10, end=20, title="T", subtitle_track=track.model_dump(),
                export_settings=ExportSettings().model_dump(mode="json"))
    with session_scope() as s:
        s.add(project)
        s.commit()
        s.add(clip)
        s.commit()
    return project, clip


def test_parse_font_filenames() -> None:
    f = parse_font_filename("Montserrat[wght].ttf")
    assert (f.family, f.weight, f.style) == ("Montserrat", "100 900", "normal")
    f = parse_font_filename("Poppins-ExtraBold.ttf")
    assert (f.family, f.weight) == ("Poppins", "800")
    f = parse_font_filename("BebasNeue-Regular.ttf")
    assert (f.family, f.weight, f.url) == ("Bebas Neue", "400", "/api/media/fonts/BebasNeue-Regular.ttf")
    assert parse_font_filename("Inter-BoldItalic.otf").style == "italic"
    assert parse_font_filename("Inter-BoldItalic.otf").weight == "700"


def test_job_to_read_makes_datetimes_aware() -> None:
    job = Job(kind="pipeline", created_at=datetime(2026, 1, 1, 12, 0), stages=[{"key": "a", "label": "A"}, {"bad": 1}])
    read = job_to_read(job)
    assert read.created_at.tzinfo is not None
    assert [s.key for s in read.stages] == ["a"]  # invalid stored stage entries are dropped


def test_render_spec_preview_and_stale(tmp_path: Path, fake_services: FakeState) -> None:
    project, clip = make_project_and_clip(tmp_path)
    spec = build_render_spec(clip, project, preview=True, write_files=False)
    assert (spec.out_width, spec.out_height, spec.fps, spec.preview) == (540, 960, 30.0, True)
    assert spec.ass_path and Path(spec.ass_path).parent == clip_dir_path(project.id, clip.id)
    assert not Path(spec.ass_path).exists()  # pure when write_files=False
    export = build_render_spec(clip, project, preview=False, write_files=False)
    assert (export.out_width, export.out_height, export.fps) == (1080, 1920, 50.0)
    assert export.output_path.endswith(f"t__{clip.id}.mp4")

    assert preview_is_stale(clip, project) is True  # never rendered
    written = build_render_spec(clip, project, preview=True, write_files=True)
    assert written.ass_path and Path(written.ass_path).is_file()
    preview = clip_dir_path(project.id, clip.id) / "preview.mp4"
    preview.write_bytes(b"mp4")
    clip.preview_path = str(preview)
    clip.preview_spec_hash = svc("rendering").spec_hash(written)
    assert preview_is_stale(clip, project) is False
    assert clip_to_read(clip, project).preview_stale is False

    # editing the subtitle text changes the ASS file name → spec hash → stale
    clip.subtitle_track = SubtitleTrack(language="en", cues=[SubtitleCue(id=0, start=0, end=1, text="bye")]).model_dump()
    assert preview_is_stale(clip, project) is True
    clip.subtitle_track = SubtitleTrack(language="en", cues=[SubtitleCue(id=0, start=0, end=1, text="hi")]).model_dump()
    assert preview_is_stale(clip, project) is False
    clip.volume = 1.5
    assert preview_is_stale(clip, project) is True
    clip.volume = 1.0
    clip.subtitles_enabled = False
    assert build_render_spec(clip, project, preview=True, write_files=False).ass_path is None


def test_ensure_subtitle_track_respects_manual_edits(tmp_path: Path, fake_services: FakeState) -> None:
    project, clip = make_project_and_clip(tmp_path)
    transcript = Transcript.model_validate({"model": "m", "language": "en", "duration": 60, "segments": [
        {"id": 0, "start": 12, "end": 14, "text": " Hello there."}]})
    track = ensure_subtitle_track(clip, project, transcript=transcript)
    assert track is not None and track.cues[0].text == "Hello there."
    clip.subtitle_track = track.model_copy(update={"edited": True}).model_dump()
    assert ensure_subtitle_track(clip, project, transcript=transcript).edited is True  # type: ignore[union-attr]
    assert ensure_subtitle_track(clip, project, transcript=transcript, force=True).edited is False  # type: ignore[union-attr]
    empty = Transcript(model="m", language="en", duration=60, segments=[])
    assert ensure_subtitle_track(clip, project, transcript=empty, force=True) is None
    assert clip.subtitle_track is None


def test_needs_translation() -> None:
    t = SubtitleTrack(language="en", cues=[SubtitleCue(id=0, start=0, end=1, text="x")])
    assert needs_translation(t, "es") and not needs_translation(t, "en-US") and not needs_translation(t, None)
    assert not needs_translation(SubtitleTrack(language="en"), "es")


def test_analysis_fingerprint_depends_on_inputs() -> None:
    s = GenerationSettings()
    base = dict(instructions="x", settings=s, llm_model="m", transcript=None, scenes=None, visual=None, vision=None)
    a = analysis_params(**base)  # type: ignore[arg-type]
    assert analysis_params(**{**base, "instructions": "x "}) == a  # type: ignore[arg-type]
    assert analysis_params(**{**base, "instructions": "y"}) != a  # type: ignore[arg-type]
    assert analysis_params(**{**base, "llm_model": None}) != a  # type: ignore[arg-type]
    assert analysis_params(**{**base, "settings": s.model_copy(update={"max_duration": 90})}) != a  # type: ignore[arg-type]
    # titles/descriptions are written in the subtitle language
    assert analysis_params(**{**base, "settings": s.model_copy(update={"subtitle_language": "es"})}) != a  # type: ignore[arg-type]
    t1 = Transcript.model_validate({"model": "m", "language": "en", "duration": 60, "segments": [
        {"id": 0, "start": 1, "end": 2, "text": " Hello."}]})
    t2 = Transcript.model_validate({"model": "m", "language": "en", "duration": 60, "segments": [
        {"id": 0, "start": 1, "end": 2, "text": " Goodbye."}]})
    assert analysis_params(**{**base, "transcript": t1}) != analysis_params(**{**base, "transcript": t2})  # type: ignore[arg-type]
    # subtitle styling does not invalidate the analysis
    styled = s.model_copy(update={"subtitles_enabled": False, "reframe_method": "center"})
    assert analysis_params(**{**base, "settings": styled}) == a  # type: ignore[arg-type]


def test_effective_config_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.schemas.settings import AppSettings
    from app.services.clips import save_app_settings

    with session_scope() as s:
        assert effective_config(s).vision_model is None  # disabled through env in tests
        save_app_settings(s, AppSettings(llm_model="x:1b", vision_model="v:2b", whisper_model="w"))
        cfg = effective_config(s)
        assert (cfg.llm_model, cfg.vision_model, cfg.whisper_model) == ("x:1b", "v:2b", "w")
        save_app_settings(s, AppSettings(vision_enabled=False, vision_model="v:2b", auto_resume=False))
        cfg = effective_config(s)
        assert cfg.vision_model is None and cfg.auto_resume is False


def test_vision_frame_budget_scales_with_duration_and_speech() -> None:
    from app.schemas.analysis import Segment, Word

    # visual-only: one frame per 8 s, clamped to [6, 40]
    assert vision_frame_budget(180.0, None) == 23
    assert vision_frame_budget(20.0, None) == 6
    assert vision_frame_budget(3600.0, None) == 40
    assert vision_frame_budget(0.0, None) == 0
    # dense dialogue (150 wpm): one frame per 30 s
    words = [Word(start=i * 0.4, end=i * 0.4 + 0.3, text=" w") for i in range(600)]
    dense = Transcript(model="m", language="en", duration=240.0,
                       segments=[Segment(id=0, start=0.0, end=240.0, text=" w" * 600, words=words)])
    assert vision_frame_budget(240.0, dense) == 8
    # sparse dialogue (25 wpm) keeps the visual budget
    sparse = Transcript(model="m", language="en", duration=240.0,
                        segments=[Segment(id=0, start=0.0, end=240.0, text=" w" * 100, words=words[:100])])
    assert vision_frame_budget(240.0, sparse) == 30
    assert vision_params("qwen", 8) != vision_params("qwen", 30)
