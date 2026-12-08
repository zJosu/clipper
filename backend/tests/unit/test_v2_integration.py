"""v2 integration with fake services (real DB, JobManager, pipeline, API): source ranges in the pipeline, automatic
composition at selection (segments from silences, AI hooks, AI zooms, brand template), clip PATCH with segment
remapping and validation, the v2 render spec (preview vs export) and the export input."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.db import session_scope
from app.main import create_app
from app.models.tables import Asset, BrandTemplateRow, Clip, Project
from app.pipeline.orchestrator import PipelineRunner
from app.pipeline.stages import base_media_key, fit_to_pieces, to_original_clock_text
from app.schemas.analysis import AudioSignals, ClipProposal, ClipScores, Scene, SceneList, SilenceInterval
from app.schemas.common import ClipOrigin, JobKind
from app.schemas.composition import BrandTemplate, Bumper, SourceRangeMap, Watermark
from app.services import source_ranges
from app.services.clips import build_render_spec
from tests.app_helpers import wait_until

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

RIGHTS = {"confirmed": True, "basis": "own_content"}


@pytest.fixture
def client(app_env: Path, fake_services: FakeState) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def upload(client: TestClient, content: bytes = b"VIDEO" * 2000) -> str:
    r = client.put("/api/uploads", params={"filename": "Talk.mp4"}, content=content,
                   headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


def create(client: TestClient, settings: dict[str, Any] | None = None, *, url: str | None = None) -> Any:
    source = {"type": "url", "url": url} if url else {"type": "upload", "upload_id": upload(client)}
    return client.post("/api/projects", json={"source": source, "settings": settings or {},
                                              "rights_confirmation": RIGHTS})


def ready(client: TestClient, settings: dict[str, Any] | None = None, *, url: str | None = None) -> dict[str, Any]:
    r = create(client, settings, url=url)
    assert r.status_code == 201, r.text
    project = r.json()
    wait_until(lambda: client.get(f"/api/jobs/{project['last_job_id']}").json()["status"] == "succeeded", 15)
    return dict(client.get(f"/api/projects/{project['id']}").json())


def clips(client: TestClient, project_id: str) -> list[dict[str, Any]]:
    return list(client.get(f"/api/projects/{project_id}/clips").json())


def db_clip(clip_id: str) -> tuple[Clip, Project]:
    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        assert clip is not None
        project = s.get(Project, clip.project_id)
        assert project is not None
        return clip, project


def error_code(resp: Any, status: int) -> str:
    assert resp.status_code == status, resp.text
    return str(resp.json()["error"]["code"])


# --------------------------------------------------------------------------- pure helpers
def test_fit_to_pieces_shrinks_to_the_best_piece_and_drops_short_leftovers() -> None:
    maps = source_ranges.build_maps([(10.0, 20.0), (100.0, 30.0)])  # work [0,20) and [20,50)
    sc = ClipScores(interest=1, retention=1, visual_quality=1, hook=1, overall=1)
    props = [ClipProposal(rank=i + 1, start=a, end=b, title="t", description="", rationale="", category="general",
                          origin=ClipOrigin.AI, scores=sc)
             for i, (a, b) in enumerate([(2, 18), (14, 40), (17, 23), (25, 45)])]
    out = fit_to_pieces(props, maps, min_duration=10)
    assert [(p.start, p.end, p.rank) for p in out] == [(2, 18, 1), (20, 40, 2), (25, 45, 3)]
    assert fit_to_pieces(props, maps[:1], 10) == props  # one piece: nothing to do


def test_original_clock_text_and_base_key() -> None:
    maps = [SourceRangeMap(work_start=0, orig_start=56.667, duration=63.458),
            SourceRangeMap(work_start=63.458, orig_start=298.958, duration=61.167)]
    assert to_original_clock_text("Escena de mucha acción en el 01:10", maps) == \
        "Escena de mucha acción en el 05:06"
    assert to_original_clock_text("00:05–00:30 chosen", maps) == "01:02–01:27 chosen"
    assert to_original_clock_text("at 01:10", []) == "at 01:10"
    assert base_media_key("yt-ab-r1x-r0123456789ab") == "yt-ab-r1x"
    assert base_media_key("yt-ab-rq") == "yt-ab-rq"


def test_split_scenes_at_boundaries() -> None:
    scenes = SceneList(threshold=27, scenes=[Scene(index=0, start=0, end=30), Scene(index=1, start=30, end=60)])
    out = source_ranges.split_scenes_at(scenes, [15.5, 30.0])
    assert [(s.index, s.start, s.end) for s in out.scenes] == [(0, 0, 15.5), (1, 15.5, 30), (2, 30, 60)]
    assert source_ranges.split_scenes_at(scenes, []) is scenes


def test_publish_texts_kind_is_delegated_by_the_pipeline_runner() -> None:
    stages = PipelineRunner().plan_stages(JobKind.PUBLISH_TEXTS, {"clip_ids": ["a", "b"]})
    assert len(stages) == 2


# --------------------------------------------------------------------------- source ranges
def test_ranged_upload_project(client: TestClient, fake_services: FakeState) -> None:
    settings = {"ranges": [{"start": 30, "end": 50}, {"start": 5, "end": 20}], "auto_hook": False}
    project = ready(client, settings)
    assert fake_services.calls.get("import_local_ranges") == 1 and "import_local" not in fake_services.calls
    # normalised (sorted) ranges stored; measured map exposed; ranged media key
    assert [(r["start"], r["end"]) for r in project["settings"]["ranges"]] == [(5, 20), (30, 50)]
    assert project["source_ranges"] == [
        {"work_start": 0.0, "orig_start": 4.5, "duration": 15.5},
        {"work_start": 15.5, "orig_start": 29.5, "duration": 20.5},
    ]
    with session_scope() as s:
        row = s.get(Project, project["id"])
        assert row is not None and row.media_key is not None
        assert row.media_key != base_media_key(row.media_key)
    # the join is a hard cut; no clip crosses it
    cuts = [sc["start"] for sc in client.get(f"/api/projects/{project['id']}/scenes").json()["scenes"]]
    assert 15.5 in cuts
    for c in clips(client, project["id"]):
        assert not source_ranges.crosses_boundary(c["start"], c["end"], [
            SourceRangeMap.model_validate(m) for m in project["source_ranges"]])
    first = min(clips(client, project["id"]), key=lambda c: c["start"])
    assert (first["start"], first["end"]) == (0, 15.5)  # (0, 25) shrunk to the first piece


def test_ranges_are_validated_on_creation(client: TestClient) -> None:
    r = create(client, {"ranges": [{"start": 5, "end": 7}]})
    assert error_code(r, 422) == "validation_error"
    r = create(client, {"ranges": [{"start": 70, "end": 90}]}, url="https://www.youtube.com/watch?v=abc")
    assert error_code(r, 422) == "validation_error"


def test_ranged_url_project_and_whole_video_reuse(client: TestClient, fake_services: FakeState) -> None:
    url = "https://www.youtube.com/watch?v=vid123"
    whole = ready(client, {"auto_hook": False}, url=url)
    assert fake_services.calls.get("import_url") == 1
    ranged = ready(client, {"ranges": [{"start": 10, "end": 30}], "auto_hook": False}, url=url)
    # the whole video is already imported by another project → the part is cut locally, nothing downloaded
    assert "import_url_ranges" not in fake_services.calls
    assert fake_services.calls.get("import_local_ranges") == 1
    assert ranged["source_ranges"][0]["orig_start"] == 9.5 and whole["source_ranges"] == []
    # whole-video selection → ordinary import, same media key as the whole project
    again = ready(client, {"ranges": [{"start": 0, "end": 60}], "auto_hook": False}, url=url)
    assert again["settings"]["ranges"] == [] and again["source_ranges"] == []


# --------------------------------------------------------------------------- automatic composition
def test_pipeline_hooks_one_llm_request_and_zooms(client: TestClient, fake_services: FakeState) -> None:
    project = ready(client)
    assert fake_services.calls.get("chat_json") == 1  # one request for every clip of the project
    cs = clips(client, project["id"])
    assert len(cs) == 2
    texts = sorted(c["overlays"][0]["text"] for c in cs)
    assert texts == ["Hook *C1* now", "Hook *C2* now"]
    for c in cs:
        hook = c["overlays"][0]
        assert (hook["kind"], hook["origin"], hook["start"], hook["end"]) == ("hook", "ai", 0, 3)
        assert len(c["segments"]) == 1 and c["duration"] == pytest.approx(c["end"] - c["start"])
        for z in c["zooms"]:
            assert z["origin"] == "ai" and 0.5 <= z["start"] < z["end"] <= c["duration"] - 0.5
    assert any(c["zooms"] for c in cs)  # fake transcript words "<n>." are numbers → emphasis


def test_pipeline_without_automations(client: TestClient, fake_services: FakeState) -> None:
    project = ready(client, {"auto_hook": False, "auto_zoom": False})
    assert "chat_json" not in fake_services.calls
    assert all(c["overlays"] == [] and c["zooms"] == [] for c in clips(client, project["id"]))


def test_hook_llm_failure_falls_back_to_titles(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(self: Any, *a: Any, **k: Any) -> Any:
        raise RuntimeError("model crashed")

    monkeypatch.setattr(sys.modules["app.services.llm"].LLMClient, "chat_json", broken)
    project = ready(client, {"auto_zoom": False})
    cs = clips(client, project["id"])
    assert sorted(c["overlays"][0]["text"] for c in cs) == ["Moment 0", "Moment 1"]
    assert any("Hook texts written from the clip titles" in w
               for w in client.get(f"/api/projects/{project['id']}").json()["analysis_warnings"])


def test_silences_become_segments_and_template_is_applied(client: TestClient, fake_services: FakeState,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules["app.services.audio"], "compute_audio_signals", lambda wav, token=None: (
        AudioSignals(sample_rate=10, rms_db=[-20.0] * 600, mean_db=-20, peak_db=-3,
                     silences=[SilenceInterval(start=10.0, end=12.0), SilenceInterval(start=40.0, end=41.5)])))
    tpl = client.post("/api/templates", json={
        "name": "Brand", "is_default": True, "hook_style": {"preset": "news"}, "hook_animation": "fade",
        "hook_duration": 2.0, "default_transition": {"type": "fade_black", "duration": 0.4}, "auto_zoom": False,
    }).json()
    project = ready(client, {"remove_silences": True, "auto_zoom": False})
    cs = sorted(clips(client, project["id"]), key=lambda c: c["start"])
    first = cs[0]
    assert [(s["start"], s["end"]) for s in first["segments"]] == [(0, 10.12), (11.88, 25)]
    assert first["segments"][1]["transition_in"] == {"type": "fade_black", "duration": 0.4}
    assert first["duration"] == pytest.approx(10.12 + 13.12)
    assert first["export_settings"]["remove_silences"] is False  # removed as visible segments
    assert first["template_id"] == tpl["id"]
    hook = first["overlays"][0]
    assert hook["origin"] == "ai" and hook["style"]["preset"] == "news" and hook["animation"] == "fade"
    assert hook["end"] == 2.0
    assert fake_services.calls.get("build_track_for_segments", 0) >= 1
    for cue in first["subtitle_track"]["cues"]:  # output time
        assert cue["end"] <= first["duration"] + 1e-6
    # render spec: several segments → segments graph with the transition
    clip, proj = db_clip(first["id"])
    spec = build_render_spec(clip, proj, preview=True, write_files=False)
    assert spec.segments is not None and len(spec.segments) == 2 and spec.keep_segments is None
    assert spec.segments[1].transition_in == "fade_black"
    assert spec.ass_path is not None


# --------------------------------------------------------------------------- PATCH /clips/{id}
def test_patch_segments_remaps_tracks(client: TestClient, fake_services: FakeState) -> None:
    project = ready(client, {"auto_zoom": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])  # (0, 25), one segment
    zooms = [{"id": "z1", "start": 13, "end": 15, "scale": 1.3, "origin": "user"},
             {"id": "z2", "start": 8, "end": 9.5, "scale": 1.2, "origin": "user"}]
    overlays = [*c["overlays"], {"id": "t1", "kind": "text", "text": "Later", "start": 14, "end": 16}]
    r = client.patch(f"/api/clips/{c['id']}", json={"zooms": zooms, "overlays": overlays})
    assert r.status_code == 200, r.text
    assert r.json()["preview_stale"] is True
    # split + delete the middle + reorder: [12, 18] then [0, 6]
    new = [{"id": "b", "start": 12, "end": 18, "transition_in": {"type": "glitch", "duration": 0.3}},
           {"id": "a", "start": 0, "end": 6}]
    r = client.patch(f"/api/clips/{c['id']}", json={"segments": new})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [(s["id"], s["start"], s["end"]) for s in out["segments"]] == [("b", 12, 18), ("a", 0, 6)]
    assert (out["start"], out["end"], out["duration"]) == (0, 18, 12)
    # hook anchored at 0; "Later" 14→2 (src 14 is in "b" at output 2); zoom 13→1; zoom at src 8 was cut
    by_id = {o["id"]: o for o in out["overlays"]}
    assert (by_id["t1"]["start"], by_id["t1"]["end"]) == (2, 4)
    hook = next(o for o in out["overlays"] if o["kind"] == "hook")
    assert (hook["start"], hook["end"]) == (0, 3)
    assert [(z["id"], z["start"], z["end"]) for z in out["zooms"]] == [("z1", 1, 3)]
    # unedited subtitles rebuilt from the transcript for the new segments (output time, never across the cut)
    cues = out["subtitle_track"]["cues"]
    assert cues and all(cue["end"] <= 12 + 1e-6 for cue in cues)
    assert fake_services.calls.get("build_track_for_segments", 0) >= 1


def test_patch_segments_with_edited_track_and_explicit_tracks(client: TestClient) -> None:
    project = ready(client, {"auto_zoom": False, "auto_hook": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])
    track = {"language": "en", "edited": True, "cues": [
        {"id": 1, "start": 1, "end": 3, "text": "keep me"}, {"id": 2, "start": 8, "end": 9, "text": "cut me"},
        {"id": 3, "start": 20, "end": 22, "text": "move me"}]}
    assert client.patch(f"/api/clips/{c['id']}", json={"subtitle_track": track}).status_code == 200
    r = client.patch(f"/api/clips/{c['id']}", json={"segments": [{"id": "x", "start": 0, "end": 5},
                                                                 {"id": "y", "start": 19, "end": 25}]})
    cues = r.json()["subtitle_track"]["cues"]
    assert [(q["text"], q["start"], q["end"]) for q in cues] == [("keep me", 1, 3), ("move me", 6, 8)]
    assert r.json()["subtitle_track"]["edited"] is True
    # tracks sent with the segments are taken as they are
    mine = [{"id": "o", "kind": "text", "text": "Mine", "start": 1, "end": 2}]
    r = client.patch(f"/api/clips/{c['id']}", json={"segments": [{"id": "x", "start": 0, "end": 4}],
                                                     "overlays": mine})
    assert r.status_code == 200, r.text
    assert [(o["id"], o["start"]) for o in r.json()["overlays"]] == [("o", 1)]


def test_patch_validation(client: TestClient) -> None:
    project = ready(client, {"auto_zoom": False, "auto_hook": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])
    url = f"/api/clips/{c['id']}"
    assert error_code(client.patch(url, json={"segments": [{"id": "a", "start": 50, "end": 70}]}),
                      422) == "validation_error"  # beyond the 60 s media
    assert client.patch(url, json={"segments": [{"id": "a", "start": 1, "end": 1.1}]}).status_code == 422
    dup = [{"id": "a", "start": 0, "end": 3}, {"id": "a", "start": 5, "end": 8}]
    assert error_code(client.patch(url, json={"segments": dup}), 422) == "validation_error"
    late = [{"id": "t", "kind": "text", "text": "x", "start": 30, "end": 31}]
    assert error_code(client.patch(url, json={"overlays": late}), 422) == "validation_error"
    zoom = [{"id": "z", "start": 20, "end": 26}]
    assert error_code(client.patch(url, json={"zooms": zoom}), 422) == "validation_error"
    r = client.patch(url, json={"zooms": [{"id": "z", "start": 20, "end": 25.04}]})  # within tolerance → clamped
    assert r.status_code == 200 and r.json()["zooms"][0]["end"] == 25
    assert error_code(client.patch(url, json={"template_id": "nope"}), 404) == "not_found"
    # one segment: start/end move it (v1); several segments: start/end are refused
    r = client.patch(url, json={"start": 2, "end": 20})
    assert r.status_code == 200 and [(s["start"], s["end"]) for s in r.json()["segments"]] == [(2, 20)]
    two = [{"id": "a", "start": 2, "end": 8}, {"id": "b", "start": 10, "end": 20}]
    assert client.patch(url, json={"segments": two}).status_code == 200
    assert error_code(client.patch(url, json={"end": 22}), 422) == "validation_error"


def test_legacy_clip_without_segments(client: TestClient) -> None:
    project = ready(client, {"auto_zoom": False, "auto_hook": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])
    with session_scope() as s:  # a v1 row: no segments / overlays / zooms stored
        row = s.get(Clip, c["id"])
        assert row is not None
        row.segments = row.overlays = row.zooms = None
        s.add(row)
        s.commit()
    got = client.get(f"/api/clips/{c['id']}").json()
    assert got["segments"] == [{"id": "s1", "start": 0, "end": 25, "transition_in": {"type": "none",
                                                                                     "duration": 0.3}}]
    assert got["overlays"] == [] and got["zooms"] == []
    clip, proj = db_clip(c["id"])
    spec = build_render_spec(clip, proj, preview=True, write_files=False)
    assert spec.segments is None and (spec.start, spec.end) == (0, 25) and spec.zooms == []
    r = client.patch(f"/api/clips/{c['id']}", json={"end": 20})
    assert r.status_code == 200 and r.json()["segments"][0]["end"] == 20


def test_manual_clip_gets_one_segment_and_the_default_template(client: TestClient) -> None:
    project = ready(client, {"auto_zoom": False, "auto_hook": True})
    tpl = client.post("/api/templates", json={"name": "B", "is_default": True,
                                              "hook_style": {"preset": "label"}}).json()
    r = client.post(f"/api/projects/{project['id']}/clips", json={"start": 31, "end": 45, "title": "Mine"})
    assert r.status_code == 201, r.text
    c = r.json()
    assert [(s["start"], s["end"]) for s in c["segments"]] == [(31, 45)]
    assert c["template_id"] == tpl["id"]
    assert [(o["kind"], o["text"], o["style"]["preset"]) for o in c["overlays"]] == [("hook", "Mine", "label")]


# --------------------------------------------------------------------------- brand at render / export
def _brand(app_env: Path) -> tuple[str, Path, Path]:
    logo = app_env / "assets" / "logo.png"
    intro = app_env / "assets" / "intro.png"
    logo.parent.mkdir(parents=True, exist_ok=True)
    logo.write_bytes(b"PNG")
    intro.write_bytes(b"PNG")
    with session_scope() as s:
        a1 = Asset(filename="logo.png", path=str(logo), kind="image", width=4, height=2)
        a2 = Asset(filename="intro.png", path=str(intro), kind="image", width=4, height=2)
        s.add(a1)
        s.add(a2)
        tpl = BrandTemplate(name="T", watermark=Watermark(asset_id=a1.id, position="bottom_left", opacity=0.5),
                            intro=Bumper(asset_id=a2.id, duration=1.5))
        row = BrandTemplateRow(name="T", data=tpl.model_dump(mode="json"))
        s.add(row)
        s.commit()
        return row.id, logo, intro


def test_brand_in_preview_and_export(client: TestClient, app_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = ready(client, {"auto_zoom": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])
    tid, logo, intro = _brand(app_env)
    r = client.patch(f"/api/clips/{c['id']}", json={
        "template_id": tid, "reviewed": True,
        "segments": [{"id": "a", "start": 0, "end": 6}, {"id": "b", "start": 12, "end": 18}],
        "zooms": [{"id": "z", "start": 1, "end": 3, "scale": 1.3}]})
    assert r.status_code == 200, r.text
    assert r.json()["preview_stale"] is True
    clip, proj = db_clip(c["id"])
    prev = build_render_spec(clip, proj, preview=True, write_files=False)
    assert prev.watermark_path == str(logo) and prev.watermark_position == "bottom_left"
    assert prev.intro_path is None  # previews keep the editor timeline (no bumpers)
    assert [(z.start, z.end, z.scale) for z in prev.zooms] == [(1, 3, 1.3)]
    exp = build_render_spec(clip, proj, preview=False, write_files=False)
    assert exp.intro_path == str(intro) and exp.intro_duration == 1.5

    captured: list[Any] = []
    real = sys.modules["app.services.export"].export_clip

    def capture(inp: Any, token: Any = None, progress: Any = None) -> Any:
        captured.append(inp)
        return real(inp, token, progress or (lambda f, m="": None))

    monkeypatch.setattr(sys.modules["app.services.export"], "export_clip", capture)
    job = client.post(f"/api/clips/{c['id']}/export", json={}).json()
    wait_until(lambda: client.get(f"/api/jobs/{job['id']}").json()["status"] == "succeeded", 15)
    inp = captured[0]
    assert [(s.start, s.end) for s in inp.segments] == [(0, 6), (12, 18)]
    assert inp.watermark.asset_id in inp.asset_paths and inp.intro.duration == 1.5
    assert [z.id for z in inp.zooms] == ["z"] and inp.overlays and inp.source_ranges == []


def test_patch_segments_without_transcript_keeps_the_subtitles(client: TestClient, app_env: Path) -> None:
    project = ready(client, {"auto_zoom": False, "auto_hook": False})
    c = min(clips(client, project["id"]), key=lambda x: x["start"])
    before = c["subtitle_track"]["cues"]
    assert before
    for f in (app_env / "cache").rglob("transcript.*.json"):  # analysis cache removed by the user
        f.unlink()
    r = client.patch(f"/api/clips/{c['id']}", json={"segments": [{"id": "a", "start": 10, "end": 25},
                                                                 {"id": "b", "start": 0, "end": 5}]})
    assert r.status_code == 200, r.text
    track = r.json()["subtitle_track"]
    assert track is not None and track["cues"]  # remapped instead of dropped
    assert track["edited"] is False


def test_ranges_are_fixed_after_creation(client: TestClient) -> None:
    project = ready(client, {"ranges": [{"start": 5, "end": 20}], "auto_hook": False})
    settings = {**project["settings"], "ranges": [], "min_score": 10}
    r = client.patch(f"/api/projects/{project['id']}", json={"settings": settings})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["min_score"] == 10
    assert [(x["start"], x["end"]) for x in r.json()["settings"]["ranges"]] == [(5, 20)]
