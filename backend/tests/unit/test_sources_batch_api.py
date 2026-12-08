"""v2 ingest endpoints: POST /api/sources/storyboard, GET /api/media/storyboards/{key}/{file},
POST /api/projects/batch (fake services, temporary data dir)."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.errors import AppError, ErrorCode
from app.db import session_scope
from app.main import create_app
from app.models.tables import Job, Project
from app.schemas.common import SourceType
from app.schemas.composition import Chapter, Storyboard, StoryboardFrame
from app.schemas.media import RightsAssessment, RightsConfirmation, SourceMetadata
from app.services import metadata as real_metadata
from app.services import storyboard as sbm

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
    assert body["error"]["code"] == code
    return body["error"]


# --------------------------------------------------------------------------- storyboard
def test_storyboard_by_url(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, int]] = []

    def fake(url: str, count: int = 60, token: Any = None) -> Storyboard:
        seen.append((url, count))
        return Storyboard(duration=734.0, frames=[StoryboardFrame(t=0.0, url="/api/media/storyboards/yt-x/a.jpg")],
                          chapters=[Chapter(title="Intro", start=0, end=60)])

    monkeypatch.setattr(sbm, "build_url_storyboard", fake)
    r = client.post("/api/sources/storyboard", json={"url": " https://www.youtube.com/watch?v=abcdefghijk ",
                                                     "count": 20})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duration"] == 734.0 and body["frames"][0]["t"] == 0.0 and body["chapters"][0]["title"] == "Intro"
    assert seen == [("https://www.youtube.com/watch?v=abcdefghijk", 20)]
    assert_error(client.post("/api/sources/storyboard", json={"url": "not a url"}), 400, "invalid_url")
    assert_error(client.post("/api/sources/storyboard", json={}), 422, "validation_error")
    assert_error(client.post("/api/sources/storyboard", json={"url": "https://a.b/c", "upload_id": "x"}),
                 422, "validation_error")
    assert_error(client.post("/api/sources/storyboard", json={"url": "https://a.b/c", "count": 3}),
                 422, "validation_error")


def test_storyboard_by_upload(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = client.put("/api/uploads", params={"filename": "clip.mp4"}, content=b"VIDEO" * 2000,
                   headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    up = r.json()
    seen: dict[str, Any] = {}

    def fake(path: Path, count: int = 60, token: Any = None, media_key: str | None = None,
             duration: float | None = None) -> Storyboard:
        seen.update(path=path, count=count, key=media_key, duration=duration)
        return Storyboard(duration=duration or 0.0)

    monkeypatch.setattr(sbm, "build_file_storyboard", fake)
    r = client.post("/api/sources/storyboard", json={"upload_id": up["id"], "count": 12})
    assert r.status_code == 200, r.text
    assert r.json() == {"duration": 60.0, "frames": [], "chapters": []}
    assert seen["count"] == 12 and seen["duration"] == 60.0 and str(seen["key"]).startswith("file-")
    assert Path(seen["path"]).is_file()
    assert_error(client.post("/api/sources/storyboard", json={"upload_id": "missing"}), 404, "not_found")


def test_storyboard_media_route(client: TestClient, app_env: Path) -> None:
    d = sbm.storyboard_dir("yt-abcdefghijk")
    d.mkdir(parents=True)
    (d / "n60_000.jpg").write_bytes(b"\xff\xd8jpeg")
    r = client.get("/api/media/storyboards/yt-abcdefghijk/n60_000.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content == b"\xff\xd8jpeg"
    assert "content-encoding" not in r.headers
    assert_error(client.get("/api/media/storyboards/yt-abcdefghijk/missing.jpg"), 404, "not_found")
    assert_error(client.get("/api/media/storyboards/yt-abcdefghijk/..%2F..%2Fclipper.db"), 404, "not_found")
    assert_error(client.get("/api/media/storyboards/..%2Fx/n60_000.jpg"), 404, "not_found")


# --------------------------------------------------------------------------- batch
@pytest.fixture
def batch_services(fake_services: FakeState, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake metadata that derives the video id from the URL, real URL canonicalisation, per-URL rights check."""
    meta_mod = sys.modules["app.services.metadata"]
    rights_mod = sys.modules["app.services.rights"]
    state: dict[str, Any] = {"active": 0, "max_active": 0, "lock": threading.Lock(), "delay": 0.0}

    def fetch_metadata(url: str, token: Any = None) -> SourceMetadata:
        with state["lock"]:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            time.sleep(state["delay"])
            vid = real_metadata.youtube_video_id(url) or "x"
            if vid.startswith("private"):
                raise AppError(ErrorCode.VIDEO_PRIVATE, "This video is private")
            return SourceMetadata(source_type=SourceType.YOUTUBE, url=url, video_id=vid, extractor="youtube",
                                  title=f"Video {vid}", author="Channel", duration=120.0)
        finally:
            with state["lock"]:
                state["active"] -= 1

    orig_validate = rights_mod.validate_confirmation

    def validate_confirmation(rights: RightsAssessment, conf: RightsConfirmation) -> None:
        orig_validate(rights, conf)
        if rights.warnings == ["reject"]:
            raise AppError(ErrorCode.DOWNLOAD_NOT_AUTHORIZED, "Basis not acceptable for this license")

    orig_assess = rights_mod.assess_rights

    def assess_rights(meta: SourceMetadata) -> RightsAssessment:
        r = orig_assess(meta)
        return r.model_copy(update={"warnings": ["reject"]}) if meta.video_id == "rejected123" else r

    monkeypatch.setattr(meta_mod, "normalize_url", real_metadata.normalize_url, raising=False)
    monkeypatch.setattr(meta_mod, "fetch_metadata", fetch_metadata)
    monkeypatch.setattr(meta_mod, "media_key_for_url", real_metadata.media_key_for_url)
    monkeypatch.setattr(rights_mod, "validate_confirmation", validate_confirmation)
    monkeypatch.setattr(rights_mod, "assess_rights", assess_rights)
    return state


def test_batch_creates_projects_and_reports_errors(client: TestClient, batch_services: dict[str, Any]) -> None:
    urls = [
        "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "https://youtu.be/aaaaaaaaaaa",  # same video → created once
        "https://www.youtube.com/watch?v=bbbbbbbbbbb&list=PL1",
        "https://www.youtube.com/watch?v=private1234",
        "not a url",
        "https://www.youtube.com/watch?v=rejected123",
    ]
    r = client.post("/api/projects/batch", json={"urls": urls, "instructions": "funny bits",
                                                 "rights_confirmation": CONFIRM})
    assert r.status_code == 201, r.text
    body = r.json()
    assert [p["source_url"] for p in body["projects"]] == [
        "https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb"]
    assert all(p["last_job"] and p["last_job"]["kind"] == "pipeline" for p in body["projects"])
    assert all(p["instructions"] == "funny bits" and p["source_ranges"] == [] for p in body["projects"])
    errors = {e["url"]: e["error"]["code"] for e in body["errors"]}
    assert errors == {
        "https://www.youtube.com/watch?v=private1234": "video_private",
        "not a url": "invalid_url",
        "https://www.youtube.com/watch?v=rejected123": "download_not_authorized",
    }
    with session_scope() as s:
        projects = s.exec(select(Project)).all()
        assert len(projects) == 2
        batch_ids = {p.batch_id for p in projects}
        assert len(batch_ids) == 1 and None not in batch_ids
        assert {p.media_key for p in projects} == {"yt-aaaaaaaaaaa", "yt-bbbbbbbbbbb"}
        assert all(p.rights_confirmation["basis"] == "own_content" and p.attribution for p in projects)
        jobs = s.exec(select(Job)).all()
        assert sorted(j.project_id for j in jobs if j.kind == "pipeline") == sorted(p.id for p in projects)


def test_batch_probes_at_most_three_at_a_time(client: TestClient, batch_services: dict[str, Any]) -> None:
    batch_services["delay"] = 0.15
    urls = [f"https://www.youtube.com/watch?v=vid{i:08d}" for i in range(7)]
    r = client.post("/api/projects/batch", json={"urls": urls, "rights_confirmation": CONFIRM})
    assert r.status_code == 201, r.text
    assert len(r.json()["projects"]) == 7
    assert 2 <= batch_services["max_active"] <= 3


def test_batch_validation(client: TestClient, batch_services: dict[str, Any]) -> None:
    url = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    r = client.post("/api/projects/batch", json={
        "urls": [url], "rights_confirmation": CONFIRM,
        "settings": {"ranges": [{"start": 10, "end": 60}]}})
    assert_error(r, 422, "validation_error")
    r = client.post("/api/projects/batch", json={"urls": [url], "rights_confirmation": {**CONFIRM,
                                                                                         "confirmed": False}})
    assert_error(r, 403, "rights_not_confirmed")
    assert_error(client.post("/api/projects/batch", json={"urls": [], "rights_confirmation": CONFIRM}),
                 422, "validation_error")
    # every URL failing is still a 201 with only errors
    r = client.post("/api/projects/batch", json={"urls": ["nope"], "rights_confirmation": CONFIRM})
    assert r.status_code == 201 and r.json()["projects"] == [] and r.json()["errors"][0]["url"] == "nope"
    with session_scope() as s:
        assert s.exec(select(Project)).all() == []


def test_openapi_documents_v2_ingest_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for method, path in (("post", "/api/sources/storyboard"), ("post", "/api/projects/batch"),
                         ("get", "/api/media/storyboards/{key}/{file}")):
        op = paths[path][method]
        assert op.get("tags") and op.get("description"), (method, path)
    assert "201" in paths["/api/projects/batch"]["post"]["responses"]
