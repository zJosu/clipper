"""v2 AI / brand endpoints with fake services and a temporary data dir: templates CRUD + apply, assets upload /
validation, publish texts (clip + project job), hook and zoom suggestions."""

from __future__ import annotations

import itertools
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError, ErrorCode
from app.main import create_app
from tests.app_helpers import wait_until

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]


def png_bytes(w: int = 4, h: int = 2) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + b"\xff\x00\x00\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class FakeLLM:
    """Ollama stand-in for the routes: answers by schema shape."""

    available = True

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def ensure_model(self, model: str, token: Any = None) -> None:
        if not FakeLLM.available:
            raise AppError(ErrorCode.LLM_UNAVAILABLE, "Ollama is not running", recoverable=True)

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], **kw: Any
                        ) -> dict[str, Any]:
        self.calls.append({"user": user, "system": system, "schema": schema})
        props = schema.get("properties", {})
        if "youtube" in props:
            return {"youtube": {"title": "Sentence number zero explained", "description": "Line one.\nLine two.",
                                "hashtags": ["#Sentences", "#Clips"]},
                    "tiktok": {"caption": "Short caption", "hashtags": ["#a", "#b", "#c"]},
                    "instagram": {"caption": "Para one.\n\nPara two.", "hashtags": ["#x"]}}
        if "alternatives" in props:
            return {"text": "Watch *this* sentence", "alternatives": ["One", "Two", "Three"]}
        raise AssertionError(f"unexpected schema {schema}")


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    from app.services import publish as svc_publish

    fake = FakeLLM()
    FakeLLM.available = True
    monkeypatch.setattr(svc_publish, "make_llm", lambda provider="ollama": fake)
    return fake


@pytest.fixture
def client(app_env: Path, fake_services: FakeState, llm: FakeLLM) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def fake_probe(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """ffprobe stand-in (real ffprobe runs in tests/integration/test_assets_int.py)."""
    from app.services import assets as svc_assets

    seen: list[Path] = []

    def probe(path: Path, kind: str, token: Any = None) -> svc_assets.ProbedAsset:
        seen.append(path)
        data = Path(path).read_bytes()
        if data.startswith(b"NOTMEDIA"):
            raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not a readable {kind}")
        if kind == "image":
            return svc_assets.ProbedAsset(width=4, height=2, duration=None)
        return svc_assets.ProbedAsset(width=1920, height=1080, duration=3.0)

    monkeypatch.setattr(svc_assets, "probe_asset", probe)
    return seen


def assert_error(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code
    return resp.json()["error"]


def ready_project(client: TestClient, basis: str = "own_content", note: str = "",
                  settings: dict[str, Any] | None = None) -> dict[str, Any]:
    r = client.put("/api/uploads", params={"filename": "My Video.mp4"}, content=b"VIDEO" * 2000,
                   headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    # pipeline automations off by default here: these tests apply templates / AI features explicitly
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": r.json()["id"]},
                                           "settings": settings or {"auto_hook": False, "auto_zoom": False},
                                           "rights_confirmation": {"confirmed": True, "basis": basis, "note": note}})
    assert r.status_code == 201, r.text
    project = r.json()
    wait_until(lambda: client.get(f"/api/jobs/{project['last_job_id']}").json()["status"] == "succeeded", 15)
    return client.get(f"/api/projects/{project['id']}").json()


def upload_asset(client: TestClient, name: str, data: bytes) -> Any:
    return client.put("/api/assets", params={"filename": name}, content=data,
                      headers={"content-type": "application/octet-stream"})


# --------------------------------------------------------------------------- assets
def test_assets_upload_list_media_delete(client: TestClient, app_env: Path, fake_probe: list[Path]) -> None:
    r = upload_asset(client, "../My Logo.png", png_bytes())
    assert r.status_code == 200, r.text
    logo = r.json()
    assert logo["kind"] == "image" and logo["filename"] == "My Logo.png" and (logo["width"], logo["height"]) == (4, 2)
    assert logo["url"].startswith(f"/api/media/assets/{logo['id']}")
    stored = app_env / "assets" / logo["id"] / "My Logo.png"
    assert stored.read_bytes() == png_bytes()
    media = client.get(logo["url"])
    assert media.status_code == 200 and media.headers["content-type"] == "image/png"
    assert media.content == png_bytes()

    r = upload_asset(client, "intro.mov", b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 100)
    assert r.status_code == 200 and r.json()["kind"] == "video" and r.json()["duration"] == 3.0
    assert [a["id"] for a in client.get("/api/assets").json()] == [r.json()["id"], logo["id"]]

    assert client.delete(f"/api/assets/{logo['id']}").status_code == 204
    assert not stored.parent.exists()
    assert_error(client.get(logo["url"]), 404, "not_found")
    assert_error(client.delete(f"/api/assets/{logo['id']}"), 404, "not_found")


def test_assets_validation(client: TestClient, app_env: Path, fake_probe: list[Path],
                           monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import assets as svc_assets

    assert_error(upload_asset(client, "logo.gif", b"GIF89a"), 422, "validation_error")
    assert_error(upload_asset(client, "logo.png", b""), 422, "validation_error")
    err = assert_error(upload_asset(client, "logo.png", b"NOTMEDIA" * 10), 400, "invalid_media")
    assert "image" in err["message"]
    monkeypatch.setattr(svc_assets, "IMAGE_MAX_BYTES", 100)
    assert_error(upload_asset(client, "big.png", b"x" * 500), 422, "validation_error")
    monkeypatch.setattr(svc_assets, "svg_supported", lambda: False)
    err = assert_error(upload_asset(client, "logo.svg", b"<svg/>"), 422, "validation_error")
    assert "PNG" in err["message"] and "librsvg" in err["message"]
    # nothing is left behind by rejected uploads
    root = app_env / "assets"
    assert not root.exists() or not any(root.iterdir())
    assert client.get("/api/assets").json() == []


# --------------------------------------------------------------------------- templates CRUD
def test_templates_crud_default_and_asset_references(client: TestClient, fake_probe: list[Path]) -> None:
    r = client.post("/api/templates", json={"name": "Plain"})
    assert r.status_code == 201, r.text
    plain = r.json()
    assert plain["is_default"] is False and plain["auto_zoom"] is True and plain["subtitle_style"]["preset"]
    r = client.post("/api/templates", json={"name": "Main", "is_default": True})
    main = r.json()
    assert main["is_default"] is True
    assert client.get("/api/settings").json()["default_template_id"] == main["id"]

    # one default at most
    r = client.put(f"/api/templates/{plain['id']}", json={**{k: v for k, v in plain.items()
                                                             if k not in ("id", "is_default")},
                                                          "name": "Plain v2", "is_default": True})
    assert r.status_code == 200 and r.json()["name"] == "Plain v2" and r.json()["is_default"]
    listed = client.get("/api/templates").json()
    assert [t["is_default"] for t in listed] == [True, False]
    assert client.get("/api/settings").json()["default_template_id"] == plain["id"]
    r = client.put(f"/api/templates/{plain['id']}", json={"name": "Plain v3", "is_default": False})
    assert not r.json()["is_default"] and client.get("/api/settings").json()["default_template_id"] is None

    # asset references are validated
    assert_error(client.post("/api/templates", json={"name": "X", "watermark": {"asset_id": "nope"}}),
                 422, "validation_error")
    logo = upload_asset(client, "logo.png", png_bytes()).json()
    video = upload_asset(client, "intro.mp4", b"\x00" * 64).json()
    assert_error(client.post("/api/templates", json={"name": "X", "watermark": {"asset_id": video["id"]}}),
                 422, "validation_error")
    r = client.post("/api/templates", json={"name": "Branded", "watermark": {"asset_id": logo["id"]},
                                            "intro": {"asset_id": video["id"]}, "outro": {"asset_id": logo["id"]}})
    assert r.status_code == 201, r.text
    branded = r.json()
    err = assert_error(client.delete(f"/api/assets/{logo['id']}"), 409, "conflict")
    assert err["details"]["templates"] == ["Branded"]
    assert_error(client.post("/api/templates", json={"name": ""}), 422, "validation_error")
    assert_error(client.get("/api/templates/missing"), 404, "not_found")
    assert_error(client.put("/api/templates/missing", json={"name": "a"}), 404, "not_found")

    # render-time resolution of the template's files
    from app.db import session_scope
    from app.services.templates import brand_assets_for

    with session_scope() as s:
        brand = brand_assets_for(s, branded["id"])
        assert brand.watermark is not None and brand.watermark.position == "top_right"
        assert brand.watermark_file is not None and brand.watermark_file.path.endswith("logo.png")
        assert brand.intro_file is not None and brand.intro_file.kind == "video" and brand.intro_file.duration == 3.0
        assert brand.outro_file is not None and brand.outro_file.kind == "image"
        assert brand_assets_for(s, None).watermark is None and brand_assets_for(s, "nope").intro is None

    assert client.delete(f"/api/templates/{branded['id']}").status_code == 204
    assert client.delete(f"/api/assets/{logo['id']}").status_code == 204
    assert_error(client.delete(f"/api/templates/{branded['id']}"), 404, "not_found")


# --------------------------------------------------------------------------- apply
def _set_segments(clip_id: str, segments: list[dict[str, Any]], **extra: Any) -> None:
    from app.db import session_scope
    from app.models.tables import Clip

    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        assert clip is not None
        clip.segments = segments
        for k, v in extra.items():
            setattr(clip, k, v)
        s.add(clip)


def test_apply_template_and_delete_clears_references(client: TestClient) -> None:
    project = ready_project(client)
    clips = client.get(f"/api/projects/{project['id']}/clips").json()
    a, b = clips[0], clips[1]
    _set_segments(a["id"], [{"id": "s1", "start": a["start"], "end": a["start"] + 10},
                            {"id": "s2", "start": a["start"] + 14, "end": a["end"]}])
    body = {
        "name": "Brand", "subtitle_style": {"preset": "clean", "uppercase": False},
        "hook_style": {"preset": "hook_box", "box_color": "#111111"}, "hook_animation": "slide_up",
        "hook_duration": 2.5, "reframe_method": "fit",
        "default_transition": {"type": "fade_black", "duration": 0.4}, "auto_zoom": True,
    }
    tpl = client.post("/api/templates", json=body).json()
    r = client.post("/api/templates/apply", json={"template_id": tpl["id"], "clip_ids": [a["id"], b["id"]]})
    assert r.status_code == 200, r.text
    out = {c["id"]: c for c in r.json()}
    ca = out[a["id"]]
    assert ca["template_id"] == tpl["id"]
    assert ca["subtitle_style"]["preset"] == "clean" and ca["subtitle_style"]["uppercase"] is False
    hooks = [o for o in ca["overlays"] if o["kind"] == "hook"]
    assert len(hooks) == 1 and hooks[0]["origin"] == "template" and hooks[0]["text"] == a["title"]
    assert hooks[0]["style"]["preset"] == "hook_box" and hooks[0]["animation"] == "slide_up"
    assert (hooks[0]["start"], hooks[0]["end"]) == (0, 2.5)
    assert ca["reframe"]["method"] == "fit"
    assert ca["segments"][0]["transition_in"]["type"] == "none"
    assert ca["segments"][1]["transition_in"] == {"type": "fade_black", "duration": 0.4}
    # fake transcript words "Sentence", "<n>." → numbers are emphasis → AI zooms away from the cut at 10 s
    assert ca["zooms"] and all(z["origin"] == "ai" for z in ca["zooms"])
    for z in ca["zooms"]:
        assert z["end"] <= 10 - 0.5 or z["start"] >= 10 + 0.5
    assert out[b["id"]]["overlays"][0]["kind"] == "hook" and len(out[b["id"]]["segments"]) == 1

    # second template: user zooms are kept, the existing template hook is restyled (not duplicated)
    user_zoom = {"id": "zu", "start": 1, "end": 2.5, "scale": 1.4, "origin": "user"}
    _set_segments(b["id"], out[b["id"]]["segments"], zooms=[user_zoom])
    tpl2 = client.post("/api/templates", json={"name": "Other", "hook_style": {"preset": "news"},
                                               "hook_duration": 4, "is_default": True}).json()
    r = client.post("/api/templates/apply", json={"template_id": tpl2["id"], "clip_ids": [b["id"]]})
    cb = r.json()[0]
    assert [z["id"] for z in cb["zooms"]] == ["zu"]
    hooks = [o for o in cb["overlays"] if o["kind"] == "hook"]
    assert len(hooks) == 1 and hooks[0]["style"]["preset"] == "news" and hooks[0]["end"] == 4
    assert cb["reframe"]["method"] == "fit"  # reframe_method None keeps the current method

    settings = {**project["settings"], "template_id": tpl2["id"]}
    assert client.patch(f"/api/projects/{project['id']}", json={"settings": settings}).status_code == 200
    assert_error(client.post("/api/templates/apply", json={"template_id": tpl2["id"], "clip_ids": ["nope"]}),
                 404, "not_found")
    assert_error(client.post("/api/templates/apply", json={"template_id": "nope", "clip_ids": [b["id"]]}),
                 404, "not_found")

    assert client.delete(f"/api/templates/{tpl2['id']}").status_code == 204
    assert client.get(f"/api/clips/{b['id']}").json()["template_id"] is None
    assert client.get(f"/api/clips/{a['id']}").json()["template_id"] == tpl["id"]
    assert client.get(f"/api/projects/{project['id']}").json()["settings"]["template_id"] is None
    assert client.get("/api/settings").json()["default_template_id"] is None


# --------------------------------------------------------------------------- publish texts
def test_clip_publish_texts(client: TestClient, llm: FakeLLM) -> None:
    project = ready_project(client, basis="other", note="Blender Foundation, CC BY 3.0")
    clip = client.get(f"/api/projects/{project['id']}/clips").json()[0]
    r = client.post(f"/api/clips/{clip['id']}/publish-texts", json={"language": "es",
                                                                     "extra_instructions": "Tono serio"})
    assert r.status_code == 200, r.text
    pub = r.json()["publish"]
    assert pub["generated"] and pub["language"] == "es"
    assert pub["youtube"]["title"] == "Sentence number zero explained"
    assert pub["youtube"]["hashtags"][0] == "#Shorts" and len(pub["youtube"]["hashtags"]) >= 3
    assert pub["youtube"]["caption"].endswith(clip["attribution_text"])  # credit line (basis "other")
    assert "Tono serio" in llm.calls[-1]["user"] and "Spanish" in llm.calls[-1]["user"]
    assert client.get(f"/api/clips/{clip['id']}").json()["publish"] == pub

    FakeLLM.available = False
    assert_error(client.post(f"/api/clips/{clip['id']}/publish-texts", json={}), 503, "llm_unavailable")
    FakeLLM.available = True
    assert_error(client.post("/api/clips/nope/publish-texts", json={}), 404, "not_found")


def test_llm_routes_do_not_hang_when_ml_lock_is_busy(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import publish as publish_api
    from app.services.jobs import get_job_manager

    project = ready_project(client)
    clip = client.get(f"/api/projects/{project['id']}/clips").json()[0]
    monkeypatch.setattr(publish_api, "ML_LOCK_WAIT_S", 0.2)
    lock = get_job_manager().ml_lock

    async def _release() -> None:
        lock.release()

    client.portal.call(lock.acquire)
    try:
        err = assert_error(client.post(f"/api/clips/{clip['id']}/publish-texts", json={}), 409, "conflict")
        assert err["recoverable"] is True
        assert_error(client.post(f"/api/clips/{clip['id']}/suggest-hook"), 409, "conflict")
    finally:
        client.portal.call(_release)
    assert client.post(f"/api/clips/{clip['id']}/suggest-hook").status_code == 200


def test_project_publish_texts_job(client: TestClient, llm: FakeLLM) -> None:
    project = ready_project(client)
    clips = client.get(f"/api/projects/{project['id']}/clips").json()
    edited = {"language": "en", "youtube": {"title": "Mine", "caption": "", "hashtags": []}, "edited": True}
    _set_segments(clips[1]["id"], None, publish=edited)  # type: ignore[arg-type]
    r = client.post(f"/api/projects/{project['id']}/publish-texts", json={"language": "en"})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["kind"] == "publish_texts" and len(job["stages"]) == len(clips)

    def _finished(job_id: str) -> dict[str, Any]:
        def _check() -> dict[str, Any] | None:
            j = client.get(f"/api/jobs/{job_id}").json()
            return j if j["status"] in ("succeeded", "failed") else None

        result: dict[str, Any] = wait_until(_check, 15)
        return result

    final = _finished(job["id"])
    assert final["status"] == "succeeded", final
    assert final["result"]["clip_ids"] == [clips[0]["id"]] and final["result"]["skipped"] == [clips[1]["id"]]
    assert [st["status"] for st in final["stages"]] == ["done", "skipped"]
    assert client.get(f"/api/clips/{clips[0]['id']}").json()["publish"]["youtube"]["title"]
    assert client.get(f"/api/clips/{clips[1]['id']}").json()["publish"]["youtube"]["title"] == "Mine"
    # the project's status is not touched by this job
    assert client.get(f"/api/projects/{project['id']}").json()["status"] == "ready"

    FakeLLM.available = False
    job = client.post(f"/api/projects/{project['id']}/publish-texts", json={}).json()
    final = _finished(job["id"])
    assert final["status"] == "failed" and final["error"]["code"] == "llm_unavailable"


def test_suggest_hook_and_zooms(client: TestClient, llm: FakeLLM) -> None:
    project = ready_project(client)
    clip = client.get(f"/api/projects/{project['id']}/clips").json()[0]
    r = client.post(f"/api/clips/{clip['id']}/suggest-hook")
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Watch *this* sentence", "alternatives": ["One", "Two", "Three"]}
    assert "[C1]" in llm.calls[-1]["user"]

    r = client.post(f"/api/clips/{clip['id']}/suggest-zooms")
    assert r.status_code == 200, r.text
    zooms = r.json()
    assert 1 <= len(zooms) <= 3 and all(z["origin"] == "ai" for z in zooms)
    for z1, z2 in itertools.pairwise(zooms):
        assert z2["start"] - z1["end"] >= 4
    assert client.get(f"/api/clips/{clip['id']}").json()["zooms"] == []  # not saved
    assert_error(client.post("/api/clips/nope/suggest-zooms"), 404, "not_found")


def test_openapi_documents_v2_ai_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for method, path in [("get", "/api/templates"), ("post", "/api/templates"), ("get", "/api/templates/{template_id}"),
                         ("put", "/api/templates/{template_id}"), ("delete", "/api/templates/{template_id}"),
                         ("post", "/api/templates/apply"), ("put", "/api/assets"), ("get", "/api/assets"),
                         ("delete", "/api/assets/{asset_id}"), ("get", "/api/media/assets/{asset_id}"),
                         ("post", "/api/clips/{clip_id}/publish-texts"),
                         ("post", "/api/projects/{project_id}/publish-texts"),
                         ("post", "/api/clips/{clip_id}/suggest-hook"), ("post", "/api/clips/{clip_id}/suggest-zooms")]:
        op = paths[path][method]
        assert op.get("tags") and op.get("description"), (method, path)
