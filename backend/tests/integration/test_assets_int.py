"""Brand asset uploads validated with the real ffprobe / FFmpeg (synthetic lavfi media)."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.services import assets as svc_assets

pytestmark = pytest.mark.integration
pytest_plugins = ["tests.app_fakes"]

FF = get_settings().ffmpeg_bin


def _ff(*args: str) -> None:
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("asset_media")
    out: dict[str, Path] = {}
    out["png"] = d / "logo.png"
    _ff("-f", "lavfi", "-i", "color=c=red@0.5:size=320x120,format=rgba", "-frames:v", "1", str(out["png"]))
    out["jpg"] = d / "logo.jpg"
    _ff("-f", "lavfi", "-i", "testsrc2=size=640x360", "-frames:v", "1", str(out["jpg"]))
    out["webp"] = d / "logo.webp"
    _ff("-f", "lavfi", "-i", "testsrc2=size=200x200", "-frames:v", "1", str(out["webp"]))
    out["mp4"] = d / "intro.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=2", "-f", "lavfi", "-i",
        "sine=duration=2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(out["mp4"]))
    out["webm"] = d / "outro.webm"
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=1", "-c:v", "libvpx-vp9", "-b:v", "200k",
        str(out["webm"]))
    out["svg"] = d / "logo.svg"
    out["svg"].write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="40">'
                          '<rect width="100" height="40" fill="#7c3aed"/></svg>', encoding="utf-8")
    return out


@pytest.fixture
def client(app_env: Path) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def _put(client: TestClient, name: str, data: bytes) -> dict:
    r = client.put("/api/assets", params={"filename": name}, content=data,
                   headers={"content-type": "application/octet-stream"})
    return {"status": r.status_code, **r.json()}


def test_real_images_and_videos(client: TestClient, media: dict[str, Path], app_env: Path) -> None:
    png = _put(client, "logo.png", media["png"].read_bytes())
    assert png["status"] == 200 and (png["kind"], png["width"], png["height"]) == ("image", 320, 120)
    jpg = _put(client, "photo.jpeg", media["jpg"].read_bytes())
    assert jpg["status"] == 200 and (jpg["width"], jpg["height"]) == (640, 360) and jpg["duration"] is None
    webp = _put(client, "logo.webp", media["webp"].read_bytes())
    assert webp["status"] == 200 and webp["kind"] == "image"
    mp4 = _put(client, "intro.mp4", media["mp4"].read_bytes())
    assert mp4["status"] == 200 and mp4["kind"] == "video" and mp4["duration"] == pytest.approx(2.0, abs=0.1)
    webm = _put(client, "outro.webm", media["webm"].read_bytes())
    assert webm["status"] == 200 and (webm["width"], webm["height"]) == (320, 240)
    r = client.get(mp4["url"], headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert len(client.get("/api/assets").json()) == 5


def test_real_validation_rejects_mismatches(client: TestClient, media: dict[str, Path], app_env: Path) -> None:
    bad = _put(client, "logo.png", b"this is not an image at all" * 10)
    assert bad["status"] == 400 and bad["error"]["code"] == "invalid_media"
    video_as_image = _put(client, "logo.png", media["mp4"].read_bytes())
    assert video_as_image["status"] == 400 and "PNG" in video_as_image["error"]["message"]
    image_as_video = _put(client, "intro.mp4", media["png"].read_bytes())
    assert image_as_video["status"] == 400 and "not a video" in image_as_video["error"]["message"]
    root = app_env / "assets"
    assert not root.exists() or not any(root.iterdir())


def test_svg_rasterized_or_rejected_clearly(client: TestClient, media: dict[str, Path]) -> None:
    res = _put(client, "logo.svg", media["svg"].read_bytes())
    if svc_assets.svg_supported():
        assert res["status"] == 200 and res["filename"].endswith(".png") and res["width"] > 0
    else:  # Homebrew ffmpeg-full has no librsvg
        assert res["status"] == 422 and "librsvg" in res["error"]["message"]
