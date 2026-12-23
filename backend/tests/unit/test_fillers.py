"""Split-screen fillers: panel math, render graph, subtitle seam, offset wrap, PATCH and the option list."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.main import create_app
from app.schemas.common import ReframeMethod
from app.schemas.composition import FillerSpec
from app.schemas.editing import ReframePlan, RenderSegment, RenderSpec
from app.services import fillers
from app.services import rendering as rd

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

CONFIRM = {"confirmed": True, "basis": "own_content", "note": ""}


def _spec(**kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path="/src/video.mp4", source_width=1920, source_height=1080, source_fps=24,
        source_has_audio=True, start=0, end=10, output_path="/out/clip.mp4", out_width=1080,
        out_height=1920, fps=30, reframe=ReframePlan(method=ReframeMethod.CENTER), encoder="h264_videotoolbox",
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


def _fc(spec: RenderSpec) -> tuple[list[str], str]:
    args = rd.build_render_args(spec)
    return args, args[args.index("-filter_complex") + 1]


# --------------------------------------------------------------------------- panel math
@pytest.mark.parametrize(("out_h", "ratio", "panels"), [
    (1920, 0.5, (960, 960)), (1920, 0.6, (1152, 768)), (1920, 0.3, (576, 1344)), (1350, 0.5, (676, 674)),
])
def test_filler_panels(out_h: int, ratio: float, panels: tuple[int, int]) -> None:
    main, fill = rd.filler_panels(out_h, ratio)
    assert (main, fill) == panels
    assert main % 2 == 0 and fill % 2 == 0 and main + fill == out_h


def test_seam_y() -> None:
    assert rd.seam_y("bottom", 0.6) == pytest.approx(0.6)
    assert rd.seam_y("top", 0.6) == pytest.approx(0.4)


# --------------------------------------------------------------------------- render graph
def test_graph_without_filler_has_no_vstack() -> None:
    args, fc = _fc(_spec())
    assert "vstack" not in fc and "-stream_loop" not in args


def test_legacy_graph_stacks_looped_filler_below() -> None:
    args, fc = _fc(_spec(filler_path="/f/loop.mp4", filler_ratio=0.5, filler_offset=12.5))
    i = args.index("/f/loop.mp4")
    assert args[i - 5:i + 1] == ["-stream_loop", "-1", "-ss", "12.5", "-i", "/f/loop.mp4"]
    # the clip is reframed to the top panel (1080×960 → crop of the 16:9 source at 9:8)
    assert "scale=1080:960" in fc
    assert ("[1:v]scale=1080:960:force_original_aspect_ratio=increase:flags=bicubic,crop=1080:960,setsar=1,"
            "fps=30,trim=end_frame=300,setpts=PTS-STARTPTS,format=yuv420p[fill]") in fc
    assert "[fill]vstack=inputs=2:shortest=1" in fc


def test_segments_graph_filler_on_top_and_ratio() -> None:
    segs = [RenderSegment(start=1, end=3), RenderSegment(start=5, end=7.5)]
    args, fc = _fc(_spec(segments=segs, filler_path="/f/loop.mp4", filler_ratio=0.6, filler_position="top"))
    fill_input = sum(1 for a in args[:args.index("/f/loop.mp4")] if a == "-i") - 1
    assert f"[{fill_input}:v]scale=1080:768:" in fc and "crop=1080:768" in fc
    assert "trim=end_frame=135" in fc  # 4.5 s at 30 fps
    assert "scale=1080:1152" in fc  # clip panel = 60 % of 1920
    assert "[fill][" in fc and "vstack=inputs=2:shortest=1" in fc  # filler first → on top


def test_spec_hash_tracks_filler() -> None:
    a = rd.spec_hash(_spec())
    b = rd.spec_hash(_spec(filler_path="/f/loop.mp4"))
    c = rd.spec_hash(_spec(filler_path="/f/loop.mp4", filler_position="top"))
    assert len({a, b, c}) == 3


# --------------------------------------------------------------------------- offsets
def test_wrapped_offset_and_duration() -> None:
    builtin = FillerSpec(kind="builtin", ref="balls", offset=150.0)
    assert fillers.filler_duration(builtin) == fillers.DURATION_S
    assert fillers.filler_duration(FillerSpec(kind="asset", ref="a")) is None  # unknown without a session
    assert fillers.wrapped_offset(150.0, fillers.DURATION_S) == pytest.approx(150.0 % fillers.DURATION_S)
    assert fillers.wrapped_offset(95.0, 40.0) == pytest.approx(15.0)
    assert fillers.wrapped_offset(95.0, 0.5) == 0.0
    assert fillers.wrapped_offset(95.0, None) == 0.0


def test_ensure_builtin_unknown() -> None:
    with pytest.raises(AppError):
        fillers.ensure_builtin("nope")


# --------------------------------------------------------------------------- API
@pytest.fixture
def client(app_env: Path, fake_services: FakeState) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def _ready_clip(client: TestClient) -> dict[str, Any]:
    from tests.app_helpers import wait_until

    r = client.put("/api/uploads", params={"filename": "v.mp4"}, content=b"VIDEO" * 2000,
                   headers={"content-type": "application/octet-stream"})
    up = r.json()
    r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": up["id"]},
                                           "instructions": "", "rights_confirmation": CONFIRM})
    assert r.status_code == 201, r.text
    project = r.json()
    wait_until(lambda: client.get(f"/api/jobs/{project['last_job_id']}").json()["status"] == "succeeded"
               or None, timeout=15)
    clips = client.get(f"/api/projects/{project['id']}/clips").json()
    return clips[0]


def test_patch_filler_set_clear_and_validate(client: TestClient) -> None:
    clip = _ready_clip(client)
    cid = clip["id"]
    assert clip["filler"] is None

    r = client.patch(f"/api/clips/{cid}", json={"filler": {"kind": "builtin", "ref": "escape", "ratio": 0.6}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filler"] == {"kind": "builtin", "ref": "escape", "ratio": 0.6, "position": "bottom",
                              "offset": 0.0}
    assert body["preview_stale"] is True

    # unrelated patch leaves the filler alone
    assert client.patch(f"/api/clips/{cid}", json={"title": "x"}).json()["filler"]["ref"] == "escape"

    for bad in ({"kind": "builtin", "ref": "nope"}, {"kind": "asset", "ref": "missing"},
                {"kind": "project", "ref": "missing"}):
        r = client.patch(f"/api/clips/{cid}", json={"filler": bad})
        assert r.status_code == 404, r.text
    r = client.patch(f"/api/clips/{cid}", json={"filler": {"kind": "builtin", "ref": "balls", "ratio": 0.9}})
    assert r.status_code == 422

    r = client.patch(f"/api/clips/{cid}", json={"filler": None})
    assert r.status_code == 200 and r.json()["filler"] is None


def test_list_fillers(client: TestClient) -> None:
    clip = _ready_clip(client)
    options = client.get("/api/fillers").json()
    builtins = [o for o in options if o["kind"] == "builtin"]
    assert [o["ref"] for o in builtins] == list(fillers.BUILTINS)
    assert all(o["media_url"] == f"/api/media/fillers/builtin/{o['ref']}" for o in builtins)
    projects = [o for o in options if o["kind"] == "project"]
    assert [o["ref"] for o in projects] == [clip["project_id"]]
    excluded = client.get("/api/fillers", params={"exclude_project": clip["project_id"]}).json()
    assert not [o for o in excluded if o["kind"] == "project"]
    assert client.get("/api/media/fillers/builtin/nope").status_code == 404
