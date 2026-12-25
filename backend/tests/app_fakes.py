"""Test helpers for the JobManager / pipeline / API tests.

* ``app_env`` fixture: temporary ``CLIPPER_DATA_DIR`` + fresh settings/engine, vision disabled.
* ``fake_services`` fixture: lightweight fakes of every service module, installed in ``sys.modules`` so
  ``app.services.clips.svc("<name>")`` returns them. Behaviour is controlled through ``FakeState``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.schemas.analysis import (
    AnalysisResult,
    AudioSignals,
    ClipCandidate,
    ClipProposal,
    ClipScores,
    Scene,
    SceneList,
    Segment,
    Transcript,
    VisualSignals,
    Waveform,
    Word,
)
from app.schemas.api import Capabilities, ModelStatus
from app.schemas.common import AspectRatio, ClipOrigin, LicenseKind, ReframeMethod, Resolution, SourceType
from app.schemas.editing import (
    CropKeyframe,
    ReframePlan,
    RenderSpec,
    SubtitleCue,
    SubtitleStyle,
    SubtitleTrack,
)
from app.schemas.media import Attribution, MediaInfo, RightsAssessment, RightsConfirmation, SourceMetadata

SERVICE_NAMES = [
    "metadata", "rights", "importer", "audio", "transcription", "scenes", "visual", "vision", "llm",
    "semantic", "selection", "reframing", "subtitles", "rendering", "export",
]


@dataclass
class FakeState:
    llm_available: bool = True
    render_delay_s: float = 0.0  # per preview, cancellable
    calls: dict[str, int] = field(default_factory=dict)
    seen_llm: list[Any] = field(default_factory=list)
    has_audio: bool = True
    duration: float = 60.0
    ranged_maps: list[Any] = field(default_factory=list)

    def hit(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1


def _progress_steps(progress: ProgressFn, n: int = 4) -> None:
    for i in range(1, n + 1):
        progress(i / n, "")


def _sleep_cancellable(seconds: float, token: CancelToken | None) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if token is not None:
            token.raise_if_cancelled()
        time.sleep(0.02)


def build_fake_modules(state: FakeState) -> dict[str, types.ModuleType]:
    mods = {n: types.ModuleType(f"app.services.{n}") for n in SERVICE_NAMES}
    mods["capabilities"] = types.ModuleType("app.core.capabilities")

    # ---------------------------------------------------------------- metadata
    m = mods["metadata"]

    def classify_url(url: str) -> SourceType:
        if "youtube.com" in url or "youtu.be" in url:
            return SourceType.YOUTUBE
        if url.startswith(("http://", "https://")):
            return SourceType.URL
        raise AppError(ErrorCode.INVALID_URL, f"Not a valid URL: {url}")

    def fetch_metadata(url: str, token: CancelToken | None = None) -> SourceMetadata:
        state.hit("fetch_metadata")
        if "private" in url:
            raise AppError(ErrorCode.VIDEO_PRIVATE, "This video is private")
        return SourceMetadata(source_type=SourceType.YOUTUBE, url=url, video_id="vid123", extractor="youtube",
                              title="Remote video", author="Channel", duration=state.duration, width=1280,
                              height=720, thumbnail_url=None)

    def probe_media(path: Path, token: CancelToken | None = None) -> MediaInfo:
        state.hit("probe_media")
        data = Path(path).read_bytes()[:16]
        if data.startswith(b"NOTVIDEO"):
            raise AppError(ErrorCode.INVALID_MEDIA, "Not a video file")
        return MediaInfo(path=str(path), duration=state.duration, size_bytes=Path(path).stat().st_size,
                         format_name="mp4", width=1280, height=720, fps=25.0, has_audio=state.has_audio)

    m.classify_url = classify_url  # type: ignore[attr-defined]
    m.fetch_metadata = fetch_metadata  # type: ignore[attr-defined]
    m.probe_media = probe_media  # type: ignore[attr-defined]
    m.media_key_for_url = lambda meta: f"yt-{meta.video_id}"  # type: ignore[attr-defined]
    m.media_key_for_file = lambda path: "file-" + hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]  # type: ignore[attr-defined]
    m.local_metadata = lambda path, filename, info: SourceMetadata(  # type: ignore[attr-defined]
        source_type=SourceType.LOCAL, title=Path(filename).stem, duration=info.duration,
        width=info.width, height=info.height)

    # ---------------------------------------------------------------- rights
    r = mods["rights"]

    def assess_rights(meta: SourceMetadata) -> RightsAssessment:
        return RightsAssessment(license_kind=LicenseKind.UNKNOWN, license_label="Unknown license",
                                reuse_allowed_by_license=False, download_permitted=True,
                                checked_at=datetime.now(UTC))

    def validate_confirmation(rights: RightsAssessment, conf: RightsConfirmation) -> None:
        if not conf.confirmed:
            raise AppError(ErrorCode.RIGHTS_NOT_CONFIRMED, "Not confirmed")

    r.assess_rights = assess_rights  # type: ignore[attr-defined]
    r.validate_confirmation = validate_confirmation  # type: ignore[attr-defined]
    r.build_attribution = lambda meta, rights, basis=None, note=None: Attribution(  # type: ignore[attr-defined]
        title=meta.title, author=meta.author, source_url=meta.url, license_label=rights.license_label,
        text=f"“{meta.title}” by {meta.author or 'unknown'}")

    # ---------------------------------------------------------------- importer
    imp = mods["importer"]

    def import_url(url: str, meta: SourceMetadata, dest: Path, token: Any = None,
                   progress: ProgressFn = noop_progress) -> Path:
        state.hit("import_url")
        out = Path(dest) / "source.mp4"
        out.write_bytes(b"FAKEVIDEO" * 1000)
        _progress_steps(progress)
        return out

    def import_local(src: Path, dest: Path, token: Any = None, progress: ProgressFn = noop_progress) -> Path:
        state.hit("import_local")
        out = Path(dest) / f"source{Path(src).suffix or '.mp4'}"
        shutil.copyfile(src, out)
        _progress_steps(progress)
        return out

    def make_source_thumbnail(media: Path, dest: Path, duration: float, url: str | None) -> Path:
        Path(dest).write_bytes(b"\xff\xd8JPEG")
        return Path(dest)

    def _ranged(dest: Path, ranges: Any, duration: float | None) -> tuple[Path, list[Any]]:
        from app.services import source_ranges

        norm = source_ranges.normalize_ranges(ranges, duration)
        out = Path(dest) / "source.mp4"
        Path(dest).mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"FAKERANGED" * 100)
        # pieces start 0.5 s before the requested start (keyframe snapping), like the real importer
        maps = source_ranges.build_maps([(max(0.0, r.start - 0.5), r.end - max(0.0, r.start - 0.5)) for r in norm])
        state.ranged_maps = maps
        return out, maps

    def import_url_ranges(url: str, meta: SourceMetadata, ranges: Any, dest: Path, token: Any = None,
                          progress: ProgressFn = noop_progress) -> tuple[Path, list[Any]]:
        state.hit("import_url_ranges")
        _progress_steps(progress)
        return _ranged(dest, ranges, meta.duration)

    def import_local_ranges(src: Path, ranges: Any, dest: Path, token: Any = None,
                            progress: ProgressFn = noop_progress) -> tuple[Path, list[Any]]:
        state.hit("import_local_ranges")
        _progress_steps(progress)
        return _ranged(dest, ranges, state.duration)

    imp.import_url_ranges = import_url_ranges  # type: ignore[attr-defined]
    imp.import_local_ranges = import_local_ranges  # type: ignore[attr-defined]
    imp.saved_range_maps = lambda dest, ranges, duration: None  # type: ignore[attr-defined]
    imp.ensure_disk_space = lambda required, path=None: None  # type: ignore[attr-defined]
    imp.import_url = import_url  # type: ignore[attr-defined]
    imp.import_local = import_local  # type: ignore[attr-defined]
    imp.make_source_thumbnail = make_source_thumbnail  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- audio
    au = mods["audio"]

    def extract_audio(media: Path, out: Path, duration: float, token: Any = None,
                      progress: ProgressFn = noop_progress) -> Path:
        state.hit("extract_audio")
        Path(out).write_bytes(b"RIFFWAVE")
        _progress_steps(progress)
        return Path(out)

    au.extract_audio = extract_audio  # type: ignore[attr-defined]
    au.compute_audio_signals = lambda wav, token=None: AudioSignals(  # type: ignore[attr-defined]
        sample_rate=10, rms_db=[-20.0] * 10, mean_db=-20, peak_db=-3)
    au.compute_waveform = lambda wav, pps=50, token=None: Waveform(  # type: ignore[attr-defined]
        peaks_per_second=pps, peaks=[0.5] * 10, duration=state.duration)

    # ---------------------------------------------------------------- transcription
    tr = mods["transcription"]

    def transcribe(wav: Path, model: str, language: str | None, token: Any = None,
                   progress: ProgressFn = noop_progress, *, audio_signals: Any = None,
                   raw_cache: Any = None) -> Transcript:
        state.hit("transcribe")
        _progress_steps(progress)
        segs = [Segment(id=i, start=i * 10.0, end=i * 10.0 + 8, text=f" Sentence number {i}.",
                        words=[Word(start=i * 10.0, end=i * 10.0 + 4, text=" Sentence"),
                               Word(start=i * 10.0 + 4, end=i * 10.0 + 8, text=f" {i}.")])
                for i in range(int(state.duration // 10))]
        return Transcript(model=model, language=language or "en", duration=state.duration, segments=segs)

    tr.transcribe = transcribe  # type: ignore[attr-defined]
    tr.is_model_available = lambda model: True  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- scenes / visual / vision
    sc = mods["scenes"]

    def make_analysis_proxy(media: Path, out: Path, width: int, fps: float, duration: float,
                            token: Any = None, progress: ProgressFn = noop_progress) -> Path:
        state.hit("proxy")
        Path(out).write_bytes(b"PROXY")
        _progress_steps(progress)
        return Path(out)

    def detect_scenes(proxy: Path, token: Any = None, progress: ProgressFn = noop_progress,
                      threshold: float = 27.0, min_scene_s: float = 1.0, *, duration: float | None = None
                      ) -> SceneList:
        state.hit("detect_scenes")
        half = state.duration / 2
        return SceneList(threshold=threshold, scenes=[Scene(index=0, start=0, end=half),
                                                      Scene(index=1, start=half, end=state.duration)])

    sc.make_analysis_proxy = make_analysis_proxy  # type: ignore[attr-defined]
    sc.detect_scenes = detect_scenes  # type: ignore[attr-defined]
    mods["visual"].analyze_visual = lambda proxy, token=None, progress=noop_progress, sample_rate=5.0: (  # type: ignore[attr-defined]
        VisualSignals(sample_rate=sample_rate, width=320, height=180))
    vi = mods["vision"]
    vi.select_keyframes = lambda scenes, visual, duration, max_frames=40: []  # type: ignore[attr-defined]
    vi.extract_keyframes = lambda media, times, out, token=None: []  # type: ignore[attr-defined]

    async def caption_keyframes(*a: Any, **k: Any) -> Any:
        raise AssertionError("vision disabled in tests")

    vi.caption_keyframes = caption_keyframes  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- llm
    class LLMClient:
        def __init__(self, base_url: str | None = None, timeout: float | None = None) -> None:
            self.base_url = base_url

        async def list_models(self, token: Any = None) -> list[str]:
            if not state.llm_available:
                raise AppError(ErrorCode.LLM_UNAVAILABLE, "Ollama is not running", recoverable=True)
            return ["qwen3.5:9b"]

        async def ensure_model(self, model: str, token: Any = None) -> None:
            if not state.llm_available:
                raise AppError(ErrorCode.MODEL_NOT_INSTALLED, f"Model {model} is not installed",
                               recoverable=True)

        async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], *,
                            images: Any = None, temperature: float = 0.2, token: Any = None) -> dict[str, Any]:
            """Hooks (v2): one entry per clip id of the schema enum, ``Hook <id>``. Motion graphics: the
            first word of every clip as a keyword, with a call to action."""
            if "clips" in schema["properties"]:
                state.hit("chat_json_motion")
                refs = schema["properties"]["clips"]["items"]["properties"]["id"]["enum"]
                return {"clips": [{"id": r, "keywords": [{"word": 0, "text": f"Key {r}", "emoji": "🔥"}],
                                   "cta": "Follow for more"} for r in refs]}
            state.hit("chat_json")
            if not state.llm_available:
                raise AppError(ErrorCode.LLM_UNAVAILABLE, "Ollama is not running", recoverable=True)
            refs = schema["properties"]["hooks"]["items"]["properties"]["id"]["enum"]
            return {"hooks": [{"id": r, "text": f"Hook *{r}* now"} for r in refs]}

        async def unload(self, model: str, token: Any = None) -> bool:
            return True

    mods["llm"].LLMClient = LLMClient  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- semantic / selection
    async def analyze_content(*, transcript: Any, scenes: Any, visual: Any, audio: Any, vision: Any,
                              duration: float, instructions: str, settings: Any, llm: Any, model: Any,
                              token: Any = None, progress: ProgressFn = noop_progress,
                              audience: Any = None) -> AnalysisResult:
        state.hit("analyze_content")
        state.seen_llm.append(llm)
        _progress_steps(progress)
        origin = ClipOrigin.AI if llm else ClipOrigin.SIGNALS
        cands = [ClipCandidate(start=s, end=s + 25, title=f"Moment {i}", description="d", rationale="r",
                               category="general", interest=70, hook=60, standalone=80, origin=origin)
                 for i, s in enumerate((0.0, 30.0))]
        return AnalysisResult(llm_model=model, instructions=instructions,
                              selection_mode="ai" if llm else "signals_only", candidates=cands)

    mods["semantic"].analyze_content = analyze_content  # type: ignore[attr-defined]

    def select_clips(analysis: AnalysisResult, **kw: Any) -> list[ClipProposal]:
        state.hit("select_clips")
        return [ClipProposal(rank=i + 1, start=c.start, end=c.end, title=c.title, description=c.description,
                             rationale=c.rationale, category=c.category, origin=c.origin,
                             scores=ClipScores(interest=70, retention=60, visual_quality=50, hook=60,
                                               overall=65 - i * 10))
                for i, c in enumerate(analysis.candidates)]

    mods["selection"].select_clips = select_clips  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- reframing / subtitles
    mods["reframing"].plan_reframe = lambda method, start, end, visual, w, h, aspect, speakers=None: ReframePlan(  # type: ignore[attr-defined]
        method=ReframeMethod(method), keyframes=[CropKeyframe(t=0, x=0.5)])
    mods["reframing"].wants_speakers = lambda *a, **k: False  # type: ignore[attr-defined]
    sub = mods["subtitles"]
    sub.PRESETS = {"bold_pop": SubtitleStyle(), "clean": SubtitleStyle(preset="clean", uppercase=False)}  # type: ignore[attr-defined]

    def build_track(transcript: Transcript, start: float, end: float, style: SubtitleStyle,
                    language: str | None) -> SubtitleTrack:
        cues = [SubtitleCue(id=i, start=round(s.start - start, 3), end=round(min(s.end, end) - start, 3),
                            text=s.text.strip())
                for i, s in enumerate(transcript.segments) if s.end > start and s.start < end and s.start >= start]
        return SubtitleTrack(language=language, cues=cues)

    async def translate_track(track: SubtitleTrack, target: str, llm: Any, model: str,
                              token: Any = None) -> SubtitleTrack:
        state.hit("translate")
        return track.model_copy(update={"language": target, "translated_from": track.language,
                                        "cues": [c.model_copy(update={"text": f"[{target}] {c.text}"})
                                                 for c in track.cues]})

    def build_track_for_segments(transcript: Transcript, segments: Any, style: SubtitleStyle,
                                 language: str | None) -> SubtitleTrack:
        state.hit("build_track_for_segments")
        cues: list[SubtitleCue] = []
        offset = 0.0
        for seg in segments:
            for c in build_track(transcript, seg.start, seg.end, style, language).cues:
                cues.append(c.model_copy(update={"id": len(cues) + 1, "start": round(c.start + offset, 3),
                                                 "end": round(c.end + offset, 3)}))
            offset += seg.end - seg.start
        return SubtitleTrack(language=language, cues=cues)

    def to_ass(track: SubtitleTrack | None, style: SubtitleStyle, w: int, h: int, fonts_dir: Any = None, *,
               overlays: Any = None) -> str:
        lines = [c.text for c in track.cues] if track else []
        lines += [f"OVERLAY {o.text} {o.start}-{o.end}" for o in overlays or []]
        return f"[Script Info]\nPlayResX: {w}\nPlayResY: {h}\n" + "\n".join(lines)

    sub.build_track = build_track  # type: ignore[attr-defined]
    sub.build_track_for_segments = build_track_for_segments  # type: ignore[attr-defined]
    sub.retime_track = lambda track, keep: track  # type: ignore[attr-defined]
    sub.to_ass = to_ass  # type: ignore[attr-defined]
    sub.to_srt = lambda track: "".join(  # type: ignore[attr-defined]
        f"{i + 1}\n00:00:00,000 --> 00:00:01,000\n{c.text}\n\n" for i, c in enumerate(track.cues))
    sub.translate_track = translate_track  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- rendering / export
    rd = mods["rendering"]

    def output_size(aspect: AspectRatio, resolution: Resolution) -> tuple[int, int]:
        return (1080, 1920)

    def render(spec: RenderSpec, token: CancelToken | None = None, progress: ProgressFn = noop_progress) -> Path:
        state.hit("render")
        steps = 10
        for i in range(steps):
            _sleep_cancellable(state.render_delay_s / steps, token)
            progress((i + 1) / steps, "")
        out = Path(spec.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 40)
        return out

    def spec_hash(spec: RenderSpec) -> str:
        data = spec.model_dump(mode="json", exclude={"output_path"})
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]

    def make_thumbnail(video: Path, out: Path, t: float = 0.5) -> Path:
        Path(out).write_bytes(b"\xff\xd8JPEG")
        return Path(out)

    rd.output_size = output_size  # type: ignore[attr-defined]
    rd.preview_size = lambda aspect: (540, 960)  # type: ignore[attr-defined]
    rd.choose_encoder = lambda prefer_hw=True: "libx264"  # type: ignore[attr-defined]
    rd.keep_segments_from_silences = lambda silences, start, end, min_s: None  # type: ignore[attr-defined]
    rd.render = render  # type: ignore[attr-defined]
    rd.spec_hash = spec_hash  # type: ignore[attr-defined]
    rd.make_thumbnail = make_thumbnail  # type: ignore[attr-defined]

    ex = mods["export"]

    class ExportInput:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

    @dataclass
    class ExportOutput:
        video_path: Path
        srt_path: Path | None
        files: list[Path] = field(default_factory=list)

    def export_clip(inp: Any, token: Any = None, progress: ProgressFn = noop_progress) -> ExportOutput:
        state.hit("export")
        _progress_steps(progress)
        base = Path(inp.out_dir) / f"{inp.slug}__{inp.clip_id}"
        video = base.with_suffix(".mp4")
        video.write_bytes(b"EXPORTED" * 100)
        srt = base.with_suffix(".srt")
        srt.write_text("1\n", encoding="utf-8")
        return ExportOutput(video_path=video, srt_path=srt, files=[video, srt])

    ex.ExportInput = ExportInput  # type: ignore[attr-defined]
    ex.export_clip = export_clip  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- capabilities
    async def get_capabilities(**kw: Any) -> Capabilities:
        return Capabilities(
            ffmpeg_path="ffmpeg", ffmpeg_version="9", ffmpeg_ok=True, has_libass=True, has_videotoolbox=True,
            has_libx264=True, ollama_reachable=True, ollama_models=["qwen3.5:9b"],
            llm=ModelStatus(name="qwen3.5:9b", installed=True), vision=None,
            whisper=ModelStatus(name="w", installed=True), face_detector=ModelStatus(name="yunet", installed=True),
            fonts=["Inter"], disk_free_gb=100.0, data_dir="/tmp")

    mods["capabilities"].get_capabilities = get_capabilities  # type: ignore[attr-defined]
    return mods


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolated data dir, settings and DB engine."""
    from app import db
    from app.config import get_settings

    data = tmp_path / "data"
    monkeypatch.setenv("CLIPPER_DATA_DIR", str(data))
    monkeypatch.setenv("CLIPPER_VISION_MODEL", "")
    monkeypatch.setenv("CLIPPER_LOG_JSON", "false")
    monkeypatch.setenv("CLIPPER_AUTO_RESUME", "true")
    get_settings.cache_clear()
    db.reset_engine()
    db.init_db()
    yield data
    db.reset_engine()
    get_settings.cache_clear()
    from app.services.jobs import set_job_manager

    set_job_manager(None)


@pytest.fixture
def fake_services(monkeypatch: pytest.MonkeyPatch) -> FakeState:
    state = FakeState()
    for name, mod in build_fake_modules(state).items():
        key = "app.core.capabilities" if name == "capabilities" else f"app.services.{name}"
        monkeypatch.setitem(sys.modules, key, mod)
    _fake_motion_render(state, monkeypatch)
    return state


def _fake_motion_render(state: FakeState, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the real (pure) motion helpers but never spawn Node/HyperFrames: the overlay render writes a stub."""
    from app.services import motion

    def render_overlay(dest: Path, spec: Any, duration: float, width: int, height: int, fps: float,
                       token: CancelToken | None = None, progress: ProgressFn | None = None) -> Path:
        state.hit("motion_render")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"motion")
        if progress is not None:
            progress(1.0, "")
        return dest

    monkeypatch.setattr(motion, "render_overlay", render_overlay)
    monkeypatch.setattr(motion, "availability", lambda: (True, None))
