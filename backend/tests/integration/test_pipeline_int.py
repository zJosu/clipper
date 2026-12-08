"""End-to-end through the REST API with the real services and real FFmpeg on synthetic media.

* ``integration``: silent ``testsrc2`` video → upload → pipeline (audio/transcription skipped) → the LLM model is
  deliberately missing → ``needs_attention`` → continue without LLM → manual clip → real preview render (Range
  206) → review → real export download.
* ``slow``: spoken audio from macOS ``say`` → full pipeline with mlx-whisper and the local Ollama model.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from tests.app_helpers import wait_until

pytest_plugins = ["tests.app_fakes"]

CONFIRM = {"confirmed": True, "basis": "own_content", "note": "synthetic test media"}


def _ffmpeg() -> str:
    return get_settings().ffmpeg_bin


def make_video(out: Path, seconds: int, audio: Path | None = None) -> Path:
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc2=size=1280x720:rate=25:duration={seconds}"]
    if audio is not None:
        cmd += ["-i", str(audio), "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
    subprocess.run(cmd, check=True)
    return out


@pytest.fixture
def real_client(app_env: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    if shutil.which(_ffmpeg()) is None and not Path(_ffmpeg()).exists():
        pytest.skip("ffmpeg not available")
    for mod in ("metadata", "importer", "scenes", "visual", "semantic", "selection", "reframing", "subtitles",
                "rendering", "export", "llm"):
        pytest.importorskip(f"app.services.{mod}")
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def wait_job(client: TestClient, job_id: str, statuses: tuple[str, ...], timeout: float = 300) -> dict[str, Any]:
    def _check() -> dict[str, Any] | None:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("failed", "cancelled") and j["status"] not in statuses:
            raise AssertionError(f"job {j['kind']} ended {j['status']}: {j['error']}")
        return j if j["status"] in statuses else None

    return wait_until(_check, timeout=timeout, interval=0.25)


def upload_file(client: TestClient, path: Path) -> dict[str, Any]:
    with path.open("rb") as f:
        r = client.put("/api/uploads", params={"filename": path.name}, content=f.read())
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.integration
def test_api_pipeline_real_services_without_llm(real_client: TestClient, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    client = real_client
    # A model name that cannot exist: the analyze stage pauses (model_not_installed / llm_unavailable)
    client.put("/api/settings", json={**client.get("/api/settings").json(),
                                      "llm_model": "clipper-missing-model:0b", "vision_enabled": False})
    video = make_video(tmp_path / "synthetic.mp4", 30)
    up = upload_file(client, video)
    assert up["media_info"]["width"] == 1280 and up["media_info"]["has_audio"] is False

    r = client.post("/api/projects", json={
        "source": {"type": "upload", "upload_id": up["id"]},
        "settings": {"min_duration": 5, "max_duration": 15, "reframe_method": "smart"},
        "rights_confirmation": CONFIRM,
    })
    assert r.status_code == 201, r.text
    project = r.json()
    job = wait_job(client, project["last_job_id"], ("needs_attention",))
    assert job["current_stage"] == "analyze"
    assert job["error"]["code"] in ("model_not_installed", "llm_unavailable")
    st = {s["key"]: s["status"] for s in job["stages"]}
    assert st["audio"] == "skipped" and st["transcribe"] == "skipped" and st["scenes"] == "done"

    client.post(f"/api/jobs/{job['id']}/continue")
    job = wait_job(client, job["id"], ("succeeded",))
    p = client.get(f"/api/projects/{project['id']}").json()
    assert p["status"] == "ready" and p["selection_mode"] == "signals_only"
    assert client.get(f"/api/projects/{project['id']}/scenes").status_code == 200

    # manual clip → real preview render
    r = client.post(f"/api/projects/{project['id']}/clips", json={"start": 2, "end": 8, "title": "Manual"})
    assert r.status_code == 201, r.text
    clip = r.json()
    jobs = client.get("/api/jobs", params={"project_id": project["id"], "kind": "preview"}).json()
    wait_job(client, jobs[0]["id"], ("succeeded",))
    clip = client.get(f"/api/clips/{clip['id']}").json()
    assert clip["preview_url"] and clip["preview_stale"] is False and clip["thumbnail_url"]
    part = client.get(clip["preview_url"], headers={"Range": "bytes=0-1023"})
    assert part.status_code == 206 and len(part.content) == 1024

    # framing change marks the preview stale (no automatic re-render)
    reframe = {**clip["reframe"], "method": "center", "keyframes": [{"t": 0, "x": 0.3, "y": 0.5}]}
    clip = client.patch(f"/api/clips/{clip['id']}", json={"reframe": reframe}).json()
    assert clip["preview_stale"] is True

    # export (requires review)
    assert client.post(f"/api/clips/{clip['id']}/export", json={}).status_code == 409
    client.patch(f"/api/clips/{clip['id']}", json={"reviewed": True})
    ej = client.post(f"/api/clips/{clip['id']}/export", json={"settings": {"resolution": "720p"}}).json()
    done = wait_job(client, ej["id"], ("succeeded",))
    assert any(f.endswith(".mp4") for f in done["result"]["files"])
    clip = client.get(f"/api/clips/{clip['id']}").json()
    dl = client.get(clip["export_url"])
    assert dl.status_code == 200 and dl.content[4:8] == b"ftyp"
    assert "attachment" in dl.headers["content-disposition"]

    # deleting the project removes its files
    media_path = Path(p["media_info"]["path"])
    assert client.delete(f"/api/projects/{project['id']}").status_code == 204
    assert not media_path.exists()


@pytest.mark.slow
@pytest.mark.integration
def test_api_pipeline_with_speech_whisper_and_llm(real_client: TestClient, tmp_path: Path) -> None:
    if shutil.which("say") is None:
        pytest.skip("macOS 'say' not available")
    pytest.importorskip("app.services.transcription")
    client = real_client
    client.put("/api/settings", json={**client.get("/api/settings").json(), "vision_enabled": False})
    text = ("Welcome to the test. Today we explain how a rocket engine works. First, fuel and oxidizer mix in "
            "the combustion chamber. Then hot gas leaves the nozzle at very high speed. That is the main idea. "
            "Thanks for watching and see you next time.")
    speech = tmp_path / "speech.aiff"
    subprocess.run(["say", "-o", str(speech), text], check=True)
    video = make_video(tmp_path / "talk.mp4", 40, audio=speech)
    up = upload_file(client, video)
    project = client.post("/api/projects", json={
        "source": {"type": "upload", "upload_id": up["id"]},
        "settings": {"min_duration": 5, "max_duration": 20, "clip_count": 2, "min_score": 0},
        "rights_confirmation": CONFIRM,
    }).json()
    job = wait_job(client, project["last_job_id"], ("succeeded", "needs_attention"), timeout=900)
    if job["status"] == "needs_attention":
        client.post(f"/api/jobs/{job['id']}/continue")
        job = wait_job(client, job["id"], ("succeeded",), timeout=900)
    p = client.get(f"/api/projects/{project['id']}").json()
    print(f"selection_mode={p['selection_mode']} warnings={p['analysis_warnings']}")
    transcript = client.get(f"/api/projects/{project['id']}/transcript").json()
    assert "rocket" in " ".join(s["text"] for s in transcript["segments"]).lower()
    clips = client.get(f"/api/projects/{project['id']}/clips").json()
    for c in clips:
        assert c["preview_url"] and c["subtitle_track"] and c["subtitle_track"]["cues"]
