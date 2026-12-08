"""REST + WebSocket contract tests (Appendix B) with fake services and a temporary data dir."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.core.paths import cache_dir, data_dir
from app.main import create_app
from tests.app_helpers import wait_until

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

CONFIRM = {"confirmed": True, "basis": "own_content", "note": ""}


@pytest.fixture
def client(app_env: Path, fake_services: FakeState) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def assert_error(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert {"message", "recoverable", "details"} <= set(body["error"])
    return body["error"]


def upload(client: TestClient, data: bytes = b"VIDEO" * 2000, name: str = "My Video.mp4") -> dict[str, Any]:
    r = client.put("/api/uploads", params={"filename": name}, content=data,
                   headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    return r.json()


def wait_job(client: TestClient, job_id: str, statuses: tuple[str, ...] = ("succeeded",)) -> dict[str, Any]:
    def _check() -> dict[str, Any] | None:
        j = client.get(f"/api/jobs/{job_id}").json()
        return j if j["status"] in statuses else None

    return wait_until(_check, timeout=15)


def ready_project(client: TestClient) -> dict[str, Any]:
    up = upload(client)
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                           "instructions": "", "rights_confirmation": CONFIRM})
    assert r.status_code == 201, r.text
    project = r.json()
    wait_job(client, project["last_job_id"])
    return client.get(f"/api/projects/{project['id']}").json()


# --------------------------------------------------------------------------- system / meta / settings
def test_system_meta_and_settings(client: TestClient) -> None:
    assert client.get("/api/system/health").json()["status"] == "ok"
    caps = client.get("/api/system/capabilities")
    assert caps.status_code == 200 and caps.json()["ffmpeg_ok"] is True
    types_ = client.get("/api/meta/content-types").json()
    assert {"id": "news", "label": "News & announcements"} in types_
    presets = client.get("/api/subtitles/presets").json()
    assert "bold_pop" in presets and presets["bold_pop"]["font_family"]
    fonts = client.get("/api/fonts").json()
    assert fonts and all(f["url"].startswith("/api/media/fonts/") for f in fonts)
    font = client.get(fonts[0]["url"])
    assert font.status_code == 200 and font.headers["content-type"].startswith("font/")

    s = client.get("/api/settings").json()
    s["llm_model"] = "other:7b"
    s["default_generation"]["min_score"] = 55
    r = client.put("/api/settings", json=s)
    assert r.status_code == 200 and r.json()["llm_model"] == "other:7b"
    assert client.get("/api/settings").json()["default_generation"]["min_score"] == 55
    bad = dict(s, default_generation={**s["default_generation"], "min_duration": 50, "max_duration": 10})
    err = assert_error(client.put("/api/settings", json=bad), 422, "validation_error")
    assert err["details"]["errors"]
    assert_error(client.get("/api/does-not-exist"), 404, "not_found")


def test_probe_source(client: TestClient) -> None:
    r = client.post("/api/sources/probe", json={"url": "https://www.youtube.com/watch?v=vid123"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["metadata"]["title"] == "Remote video" and body["cached"] is False
    assert body["rights"]["requires_user_confirmation"] is True and body["attribution"]["text"]
    assert_error(client.post("/api/sources/probe", json={"url": "https://youtube.com/watch?v=private"}),
                 403, "video_private")
    assert_error(client.post("/api/sources/probe", json={"url": "not a url"}), 400, "invalid_url")


# --------------------------------------------------------------------------- uploads
def test_upload_stream_and_invalid_media(client: TestClient, app_env: Path) -> None:
    up = upload(client, b"VIDEO" * 300_000, name="../../evil name?.mp4")  # > write buffer
    assert up["size_bytes"] == 1_500_000 and up["filename"] == "evil name_.mp4"
    assert up["media_info"]["duration"] == 60.0
    bad = client.put("/api/uploads", params={"filename": "x.mp4"}, content=b"NOTVIDEO" * 10)
    assert_error(bad, 400, "invalid_media")
    folders = list((app_env / "uploads").iterdir())
    assert len(folders) == 1  # the invalid upload was deleted
    assert_error(client.put("/api/uploads", params={"filename": "x.mp4"}, content=b""), 422, "validation_error")
    assert_error(client.put("/api/uploads", content=b"abc"), 422, "validation_error")  # missing filename


# --------------------------------------------------------------------------- projects
def test_project_rights_must_be_confirmed(client: TestClient) -> None:
    up = upload(client)
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                           "rights_confirmation": {**CONFIRM, "confirmed": False}})
    assert_error(r, 403, "rights_not_confirmed")
    r = client.post("/api/projects", json={"source": {"type": "url", "url": "https://youtube.com/watch?v=private"},
                                           "rights_confirmation": CONFIRM})
    assert_error(r, 403, "video_private")
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": "missing"},
                                           "rights_confirmation": CONFIRM})
    assert_error(r, 404, "not_found")
    assert_error(client.post("/api/projects", json={"source": {"type": "ftp"}}), 422, "validation_error")


def test_project_lifecycle_endpoints(client: TestClient) -> None:
    up = upload(client)
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                           "instructions": "funny parts", "rights_confirmation": CONFIRM})
    assert r.status_code == 201
    created = r.json()
    assert created["status"] == "queued" and created["last_job"]["kind"] == "pipeline"
    assert created["rights_confirmation"]["confirmed"] is True and created["rights_confirmed_at"]
    # the same upload cannot back two projects
    again = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                               "rights_confirmation": CONFIRM})
    assert_error(again, 409, "conflict")
    pid = created["id"]
    job = wait_job(client, created["last_job_id"])
    assert [s["key"] for s in job["stages"]][-1] == "previews"

    p = client.get(f"/api/projects/{pid}").json()
    assert p["status"] == "ready" and p["clip_count"] == 2 and p["title"] == "My Video"
    assert p["source_video_url"].startswith(f"/api/media/projects/{pid}/source?v=")
    assert p["thumbnail_url"] and p["attribution"]["text"] and p["media_info"]["width"] == 1280
    lst = client.get("/api/projects", params={"q": "my vid"}).json()
    assert [x["id"] for x in lst] == [pid]
    assert client.get("/api/projects", params={"q": "zzz"}).json() == []

    r = client.patch(f"/api/projects/{pid}", json={"title": "Renamed"})
    assert r.status_code == 200 and r.json()["title"] == "Renamed"
    assert_error(client.patch(f"/api/projects/{pid}", json={"title": "  "}), 422, "validation_error")

    assert client.get(f"/api/projects/{pid}/transcript").json()["language"] == "en"
    assert len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"]) == 2
    assert client.get(f"/api/projects/{pid}/waveform").json()["peaks_per_second"] == 50
    assert_error(client.get("/api/projects/nope"), 404, "not_found")
    assert_error(client.get("/api/projects/nope/transcript"), 404, "not_found")

    rj = client.post(f"/api/projects/{pid}/reanalyze", json={"instructions": "only explosions"})
    assert rj.status_code == 200 and rj.json()["kind"] == "reanalyze"
    assert_error(client.post(f"/api/projects/{pid}/reanalyze", json={}), 409, "conflict")
    wait_job(client, rj.json()["id"])
    assert client.get(f"/api/projects/{pid}").json()["instructions"] == "only explosions"


def test_url_project_and_delete(client: TestClient, app_env: Path) -> None:
    r = client.post("/api/projects", json={"source": {"type": "url", "url": "https://www.youtube.com/watch?v=vid123"},
                                           "rights_confirmation": CONFIRM})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["title"] == "Remote video" and p["source_type"] == "youtube" and p["rights"]
    wait_job(client, p["last_job_id"])
    media = Path(client.get(f"/api/projects/{p['id']}").json()["media_info"]["path"])
    assert media.is_file()
    key_dir = cache_dir("yt-vid123")
    assert any(key_dir.iterdir())
    # probe now reports the media as cached
    assert client.post("/api/sources/probe", json={"url": "https://www.youtube.com/watch?v=vid123"}).json()["cached"]
    r = client.delete(f"/api/projects/{p['id']}")
    assert r.status_code == 204
    assert not media.exists() and not key_dir.exists()
    assert not (app_env / "projects" / p["id"]).exists()
    assert_error(client.get(f"/api/projects/{p['id']}"), 404, "not_found")
    assert client.get("/api/jobs", params={"project_id": p["id"]}).json() == []


# --------------------------------------------------------------------------- clips
def test_clip_endpoints(client: TestClient, fake_services: FakeState) -> None:
    p = ready_project(client)
    pid = p["id"]
    clips = client.get(f"/api/projects/{pid}/clips", params={"sort": "score"}).json()
    assert len(clips) == 2 and clips[0]["scores"]["overall"] >= clips[1]["scores"]["overall"]
    c = clips[0]
    cid = c["id"]
    assert c["preview_stale"] is False and c["duration"] == pytest.approx(25.0)
    assert client.get(f"/api/clips/{cid}").json()["id"] == cid
    assert_error(client.get("/api/clips/nope"), 404, "not_found")

    # validation: end before start, below minimum, beyond the video
    assert_error(client.patch(f"/api/clips/{cid}", json={"start": 10, "end": 5}), 422, "validation_error")
    assert_error(client.patch(f"/api/clips/{cid}", json={"start": 10, "end": 10.5}), 422, "validation_error")
    assert_error(client.patch(f"/api/clips/{cid}", json={"end": 999}), 422, "validation_error")
    assert_error(client.patch(f"/api/clips/{cid}", json={"status": "exported"}), 422, "validation_error")

    # timing change → subtitles rebuilt from the transcript, preview becomes stale
    r = client.patch(f"/api/clips/{cid}", json={"start": 10, "end": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["start"] == 10 and body["preview_stale"] is True
    assert body["subtitle_track"]["cues"][0]["text"].startswith("Sentence number 1")
    # manual subtitle edits are kept on later timing changes
    track = body["subtitle_track"]
    track["cues"][0]["text"] = "Edited!"
    body = client.patch(f"/api/clips/{cid}", json={"subtitle_track": track}).json()
    assert body["subtitle_track"]["edited"] is True
    body = client.patch(f"/api/clips/{cid}", json={"end": 28}).json()
    assert body["subtitle_track"]["cues"][0]["text"] == "Edited!"

    srt = client.get(f"/api/clips/{cid}/subtitles.srt")
    assert srt.status_code == 200 and "Edited!" in srt.text and "attachment" in srt.headers["content-disposition"]
    ass = client.get(f"/api/clips/{cid}/subtitles.ass")
    assert ass.status_code == 200 and "PlayResX: 1080" in ass.text

    regen = client.post(f"/api/clips/{cid}/subtitles/regenerate", json={"language": "fr"})
    assert regen.status_code == 200
    assert regen.json()["subtitle_track"]["language"] == "fr"
    assert regen.json()["subtitle_track"]["edited"] is False

    job = client.post(f"/api/clips/{cid}/preview").json()
    assert job["kind"] == "preview"
    wait_job(client, job["id"])
    assert client.get(f"/api/clips/{cid}").json()["preview_stale"] is False

    # export requires review
    assert_error(client.post(f"/api/clips/{cid}/export", json={}), 409, "not_reviewed")
    other = clips[1]["id"]
    err = assert_error(client.post("/api/exports/batch", json={"clip_ids": [cid, other]}), 409, "not_reviewed")
    assert set(err["details"]["clip_ids"]) == {cid, other}
    assert client.patch(f"/api/clips/{cid}", json={"reviewed": True, "creator_notes": "My take"}).json()["reviewed"]
    ej = client.post(f"/api/clips/{cid}/export", json={"settings": {"resolution": "720p"}})
    assert ej.status_code == 200
    done = wait_job(client, ej.json()["id"])
    assert done["result"]["files"]
    exported = client.get(f"/api/clips/{cid}").json()
    assert exported["status"] == "exported" and exported["export_url"] and exported["exported_at"]
    assert exported["export_settings"]["resolution"] == "720p"
    dl = client.get(exported["export_url"])
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert f"__{cid}.mp4" in dl.headers["content-disposition"]
    client.patch(f"/api/clips/{other}", json={"reviewed": True})
    bj = client.post("/api/exports/batch", json={"clip_ids": [cid, other]})
    assert bj.status_code == 200 and bj.json()["project_id"] == pid
    assert_error(client.post("/api/exports/batch", json={"clip_ids": []}), 422, "validation_error")
    assert_error(client.post("/api/exports/batch", json={"clip_ids": ["nope"]}), 404, "not_found")
    wait_job(client, bj.json()["id"])

    # manual clip creation
    r = client.post(f"/api/projects/{pid}/clips", json={"start": 5, "end": 15})
    assert r.status_code == 201, r.text
    manual = r.json()
    assert manual["origin"] == "manual" and manual["title"] == "Clip 0:05–0:15"
    assert manual["subtitle_track"]["cues"]
    assert_error(client.post(f"/api/projects/{pid}/clips", json={"start": 5, "end": 5.5}), 422, "validation_error")
    jobs = client.get("/api/jobs", params={"project_id": pid, "kind": "preview"}).json()
    assert any(j["status"] in ("queued", "running", "succeeded") for j in jobs)

    assert client.delete(f"/api/clips/{manual['id']}").status_code == 204
    assert_error(client.get(f"/api/clips/{manual['id']}"), 404, "not_found")


def test_library(client: TestClient) -> None:
    p = ready_project(client)
    lib = client.get("/api/library/clips", params={"sort": "score"}).json()
    assert lib["total"] == 2 and lib["items"][0]["project_title"] == p["title"]
    assert lib["items"][0]["scores"]["overall"] >= lib["items"][1]["scores"]["overall"]
    assert client.get("/api/library/clips", params={"min_score": 60}).json()["total"] == 1
    assert client.get("/api/library/clips", params={"q": "Moment 1"}).json()["total"] == 1
    assert client.get("/api/library/clips", params={"status": "exported"}).json()["total"] == 0
    page = client.get("/api/library/clips", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    assert_error(client.get("/api/library/clips", params={"sort": "bogus"}), 422, "validation_error")


# --------------------------------------------------------------------------- jobs
def test_job_control_endpoints(client: TestClient, fake_services: FakeState) -> None:
    fake_services.llm_available = False
    up = upload(client)
    p = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                           "rights_confirmation": CONFIRM}).json()
    job = wait_job(client, p["last_job_id"], ("needs_attention",))
    assert job["error"]["code"] == "model_not_installed" and job["error"]["recoverable"] is True
    assert client.get(f"/api/projects/{p['id']}").json()["status"] == "processing"
    assert any(j["id"] == job["id"] for j in client.get("/api/jobs", params={"status": "needs_attention"}).json())
    r = client.post(f"/api/jobs/{job['id']}/continue")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    wait_job(client, job["id"])
    assert client.get(f"/api/projects/{p['id']}").json()["selection_mode"] == "signals_only"
    assert_error(client.post(f"/api/jobs/{job['id']}/continue"), 409, "conflict")
    assert_error(client.post(f"/api/jobs/{job['id']}/cancel"), 409, "conflict")
    assert_error(client.post(f"/api/jobs/{job['id']}/retry"), 409, "conflict")
    assert_error(client.get("/api/jobs/nope"), 404, "not_found")
    assert_error(client.post("/api/jobs/nope/cancel"), 404, "not_found")

    # cancel a running preview, then retry it
    fake_services.render_delay_s = 30
    clip = client.get(f"/api/projects/{p['id']}/clips").json()[0]
    pj = client.post(f"/api/clips/{clip['id']}/preview").json()
    wait_job(client, pj["id"], ("running",))
    c = client.post(f"/api/jobs/{pj['id']}/cancel")
    assert c.status_code == 200 and c.json()["status"] == "cancelled"
    fake_services.render_delay_s = 0
    rr = client.post(f"/api/jobs/{pj['id']}/retry")
    assert rr.status_code == 200 and rr.json()["status"] in ("queued", "running")
    wait_job(client, pj["id"])


# --------------------------------------------------------------------------- media
def test_media_range_and_checks(client: TestClient, app_env: Path) -> None:
    p = ready_project(client)
    src = client.get(p["source_video_url"])
    assert src.status_code == 200 and src.headers["accept-ranges"] == "bytes"
    assert src.headers["content-type"] == "video/mp4"
    part = client.get(p["source_video_url"], headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    assert part.headers["content-range"].startswith("bytes 0-99/")
    assert "content-encoding" not in part.headers  # never gzip media
    clip = client.get(f"/api/projects/{p['id']}/clips").json()[0]
    prev = client.get(clip["preview_url"], headers={"Range": "bytes=10-"})
    assert prev.status_code == 206
    thumb = client.get(clip["thumbnail_url"])
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    assert client.get(p["thumbnail_url"]).status_code == 200
    assert_error(client.get(f"/api/media/clips/{clip['id']}/export"), 404, "not_found")
    assert_error(client.get("/api/media/fonts/..%2F..%2Fpyproject.toml"), 404, "not_found")
    assert_error(client.get("/api/media/projects/nope/source"), 404, "not_found")

    # a DB path outside data_dir is never served
    from app.db import session_scope
    from app.models.tables import Project

    with session_scope() as s:
        row = s.get(Project, p["id"])
        assert row is not None
        row.thumbnail_path = str(Path(__file__).resolve())
        s.add(row)
        s.commit()
    assert_error(client.get(f"/api/media/projects/{p['id']}/thumbnail"), 404, "not_found")
    assert data_dir() == app_env


def test_json_responses_are_gzipped(client: TestClient) -> None:
    ready_project(client)
    r = client.get("/api/library/clips", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip"


def test_trim_does_not_wait_for_ml_lock_and_translates_in_background(
    client: TestClient, fake_services: FakeState
) -> None:
    from app.services.jobs import get_job_manager

    p = ready_project(client)
    pid = p["id"]
    settings = {**p["settings"], "subtitle_language": "es"}
    assert client.patch(f"/api/projects/{pid}", json={"settings": settings}).status_code == 200
    cid = client.get(f"/api/projects/{pid}/clips").json()[0]["id"]
    lock = get_job_manager().ml_lock

    async def _release() -> None:
        lock.release()

    client.portal.call(lock.acquire)  # e.g. a long Whisper/LLM stage of another project
    try:
        t0 = time.monotonic()
        r = client.patch(f"/api/clips/{cid}", json={"start": 10, "end": 30})
        assert r.status_code == 200 and time.monotonic() - t0 < 2
        assert r.json()["subtitle_track"]["language"] == "en"  # source language until the LLM is free
    finally:
        client.portal.call(_release)
    wait_until(lambda: client.get(f"/api/clips/{cid}").json()["subtitle_track"]["language"] == "es")
    assert client.get(f"/api/clips/{cid}").json()["subtitle_track"]["cues"][0]["text"].startswith("[es]")

    # manual clips get the same translation (done by their PREVIEW job before rendering)
    r = client.post(f"/api/projects/{pid}/clips", json={"start": 40, "end": 55, "title": "Manual"})
    assert r.status_code == 201, r.text
    wait_until(lambda: client.get(f"/api/clips/{r.json()['id']}").json()["preview_url"])
    manual = client.get(f"/api/clips/{r.json()['id']}").json()
    assert manual["subtitle_track"]["language"] == "es" and manual["preview_stale"] is False


# --------------------------------------------------------------------------- websocket
def test_websocket_receives_job_updates(client: TestClient) -> None:
    up = upload(client)
    with client.websocket_connect("/api/ws") as ws:
        r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                               "rights_confirmation": CONFIRM})
        job_id = r.json()["last_job_id"]
        statuses: list[str] = []
        types_seen: set[str] = set()
        while "succeeded" not in statuses:
            msg = ws.receive_json()
            types_seen.add(msg["type"])
            if msg["type"] == "job.updated" and msg["data"]["id"] == job_id:
                statuses.append(msg["data"]["status"])
                assert {"stages", "progress", "current_stage"} <= set(msg["data"])
        assert statuses[0] == "queued" and "running" in statuses
        assert {"project.updated", "clips.changed", "clip.updated"} <= types_seen


def test_openapi_documents_every_endpoint(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    expected = [
        ("get", "/api/system/health"), ("get", "/api/system/capabilities"), ("get", "/api/settings"),
        ("put", "/api/settings"), ("get", "/api/meta/content-types"), ("get", "/api/subtitles/presets"),
        ("get", "/api/fonts"), ("post", "/api/sources/probe"), ("put", "/api/uploads"), ("get", "/api/projects"),
        ("post", "/api/projects"), ("get", "/api/projects/{project_id}"), ("patch", "/api/projects/{project_id}"),
        ("delete", "/api/projects/{project_id}"), ("post", "/api/projects/{project_id}/reanalyze"),
        ("get", "/api/projects/{project_id}/transcript"), ("get", "/api/projects/{project_id}/scenes"),
        ("get", "/api/projects/{project_id}/waveform"), ("get", "/api/projects/{project_id}/clips"),
        ("post", "/api/projects/{project_id}/clips"), ("get", "/api/clips/{clip_id}"),
        ("patch", "/api/clips/{clip_id}"), ("delete", "/api/clips/{clip_id}"),
        ("post", "/api/clips/{clip_id}/subtitles/regenerate"), ("post", "/api/clips/{clip_id}/preview"),
        ("post", "/api/clips/{clip_id}/export"), ("post", "/api/exports/batch"),
        ("get", "/api/clips/{clip_id}/subtitles.srt"), ("get", "/api/clips/{clip_id}/subtitles.ass"),
        ("get", "/api/library/clips"), ("get", "/api/jobs"), ("get", "/api/jobs/{job_id}"),
        ("post", "/api/jobs/{job_id}/cancel"), ("post", "/api/jobs/{job_id}/retry"),
        ("post", "/api/jobs/{job_id}/continue"), ("get", "/api/media/projects/{project_id}/source"),
        ("get", "/api/media/projects/{project_id}/thumbnail"), ("get", "/api/media/clips/{clip_id}/preview"),
        ("get", "/api/media/clips/{clip_id}/thumbnail"), ("get", "/api/media/clips/{clip_id}/export"),
        ("get", "/api/media/fonts/{file}"),
    ]
    for method, path in expected:
        op = paths[path][method]
        assert op.get("tags") and op.get("description"), (method, path)
    assert paths["/api/projects"]["post"]["responses"]["201"]["content"]["application/json"]["schema"]["$ref"] \
        .endswith("/ProjectRead")
    assert "ErrorResponse" in spec["components"]["schemas"]
