"""Active speaker Smart Crop: voice → face matching, face identities, speaker shots and the cut plan."""

from __future__ import annotations

import itertools
from pathlib import Path

import numpy as np
import pytest

from app.schemas.analysis import (
    InterestPoint,
    PersonBox,
    SpeakerTrack,
    SpeakerTurn,
    VisualSample,
    VisualSignals,
)
from app.schemas.common import AspectRatio, ReframeMethod
from app.services import reframing as rf
from app.services import speakers as sp

pytest_plugins = ["tests.app_fakes"]

FPS = 12.5
LEFT = PersonBox(person=0, x=0.10, y=0.2, w=0.08, h=0.16)  # interviewer
RIGHT = PersonBox(person=1, x=0.80, y=0.2, w=0.08, h=0.16)  # guest, too far to share the 9:16 crop


def _track(turns: list[tuple[float, float, int, int | None]], seconds: float = 12.0) -> SpeakerTrack:
    n = int(seconds * FPS)
    return SpeakerTrack(start=100.0, end=100.0 + seconds, fps=FPS, frames=[[LEFT, RIGHT] for _ in range(n)],
                        turns=[SpeakerTurn(start=100 + a, end=100 + b, voice=v, person=p) for a, b, v, p in turns])


def _visual(seconds: float = 12.0) -> VisualSignals:
    faces = [(LEFT.x, LEFT.y, LEFT.w, LEFT.h), (RIGHT.x, RIGHT.y, RIGHT.w, RIGHT.h)]
    samples = [VisualSample(t=100 + i / 5, motion=0.1, sharpness=0.5, brightness=0.5, colorfulness=0.5, faces=2,
                            face_boxes=faces, interest=InterestPoint(x=0.14, y=0.28, weight=0.9), saliency_spread=0.8)
               for i in range(int(seconds * 5))]
    return VisualSignals(sample_rate=5, width=320, height=180, samples=samples)


# --------------------------------------------------------------------------- matching
def test_assign_voices_picks_the_moving_lips() -> None:
    rng = np.random.default_rng(0)
    n = int(10 * FPS)
    turns = [(0.0, 5.0, 7), (5.0, 10.0, 3)]  # voice 7 then voice 3
    activity = []
    for k in range(n):
        talking = 0 if k < n / 2 else 1
        activity.append({p: float(rng.uniform(0.1, 0.2) + (0.4 if p == talking else 0.0)) for p in (0, 1)})
    assert sp.assign_voices(turns, activity, start=0.0, fps=FPS) == {7: 0, 3: 1}


def test_assign_voices_leaves_unclear_voices_unmatched() -> None:
    rng = np.random.default_rng(1)
    activity = [{0: float(rng.uniform(0.1, 0.3)), 1: float(rng.uniform(0.1, 0.3))} for _ in range(125)]
    assert sp.assign_voices([(0.0, 10.0, 0)], activity, start=0.0, fps=FPS) == {}
    # a single visible person gives no comparison either
    assert sp.assign_voices([(0.0, 10.0, 0)], [{0: 0.5}] * 125, start=0.0, fps=FPS) == {}


def test_cluster_identities_joins_tracks_of_the_same_face() -> None:
    rng = np.random.default_rng(2)
    a, b = rng.normal(size=128), rng.normal(size=128)

    def feats(base: np.ndarray, k: int) -> list[np.ndarray]:
        out = []
        for _ in range(k):
            v = base + 0.3 * rng.normal(size=128)
            out.append(v / np.linalg.norm(v))
        return out

    ids = sp.cluster_identities({1: feats(a, 10), 2: feats(b, 8), 3: feats(a, 4), 4: []})
    assert ids[1] == ids[3] != ids[2]
    assert 4 not in ids


def test_unavailable_without_models(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sp, "SEGMENTATION_MODEL", tmp_path / "missing.onnx")
    assert not sp.available()
    assert sp.speaker_track(tmp_path / "v.mp4", tmp_path / "a.wav", 0, 10) is None


# --------------------------------------------------------------------------- shots and plan
def test_speaker_shots_follow_voices_and_absorb_short_turns() -> None:
    track = _track([(0.0, 4.0, 0, 0), (4.2, 8.0, 1, 1), (8.1, 8.6, 0, 0), (8.8, 12.0, 1, 1)])
    shots = rf.speaker_shots(track, 100.0, 112.0)
    assert [s[2] for s in shots] == [0, 1]  # the 0.5 s "yes" of person 0 does not cut
    assert shots[0][0] == 0.0 and shots[-1][1] == pytest.approx(12.0)
    assert shots[1][0] == pytest.approx(4.2, abs=0.1)
    # unmatched voices and silences hold the current shot
    assert rf.speaker_shots(_track([(0.0, 12.0, 5, None)]), 100.0, 112.0) == []


def test_smart_plan_pans_to_the_speaker() -> None:
    track = _track([(0.0, 5.0, 0, 0), (5.0, 12.0, 1, 1)])
    visual = _visual()
    assert rf.wants_speakers(visual, 100, 112, 1920, 1080, AspectRatio.VERTICAL)
    plan = rf.plan_reframe(ReframeMethod.SMART, 100, 112, visual, 1920, 1080, AspectRatio.VERTICAL, speakers=track)
    assert plan.source == "faces+speaker"
    before = rf.crop_at(plan, 1920, 1080, 9, 16, 4.5)
    after = rf.crop_at(plan, 1920, 1080, 9, 16, 6.5)
    left_c, right_c = (LEFT.x + LEFT.w / 2) * 1920, (RIGHT.x + RIGHT.w / 2) * 1920
    assert before.x <= left_c <= before.x + before.w
    assert after.x <= right_c <= after.x + after.w
    # same camera all along: the switch is a smooth pan that starts just before the turn and eases in and out
    pan = [k for k in plan.keyframes if 4.5 <= k.t <= 6.5]
    assert pan[0].t == pytest.approx(5.0 - rf.GLIDE_LEAD_S, abs=0.05)
    assert 0.7 <= pan[-1].t - pan[0].t <= rf.GLIDE_MAX_S + 0.05
    xs = [k.x for k in pan]
    assert xs == sorted(xs)  # monotonic: no overshoot
    steps = [b - a for a, b in itertools.pairwise(xs)]
    assert steps[0] < max(steps) and steps[-1] < max(steps)  # eased start and stop
    assert max(steps) < 0.6 * (xs[-1] - xs[0])  # never a jump
    # without speakers: the previous behaviour (biggest face / two-shot)
    assert rf.plan_reframe(ReframeMethod.SMART, 100, 112, visual, 1920, 1080,
                           AspectRatio.VERTICAL).source != "faces+speaker"


def test_wants_speakers_only_when_the_group_does_not_fit() -> None:
    assert not rf.wants_speakers(None, 0, 10, 1920, 1080, AspectRatio.VERTICAL)
    near = VisualSignals(sample_rate=5, width=320, height=180, samples=[
        VisualSample(t=i / 5, motion=0.1, sharpness=0.5, brightness=0.5, colorfulness=0.5, faces=2,
                     face_boxes=[(0.40, 0.2, 0.06, 0.12), (0.52, 0.2, 0.06, 0.12)],
                     interest=InterestPoint(x=0.5, y=0.3, weight=0.9)) for i in range(50)])
    assert not rf.wants_speakers(near, 0, 10, 1920, 1080, AspectRatio.VERTICAL)  # framed as a group


# --------------------------------------------------------------------------- API
def test_smart_reframe_endpoint(app_env: Path, fake_services: object) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.app_helpers import wait_until

    with TestClient(create_app()) as client:
        r = client.put("/api/uploads", params={"filename": "v.mp4"}, content=b"VIDEO" * 2000,
                       headers={"content-type": "application/octet-stream"})
        r = client.post("/api/projects", json={"source": {"type": "upload", "upload_id": r.json()["id"]},
                                               "instructions": "",
                                               "rights_confirmation": {"confirmed": True, "basis": "own_content",
                                                                       "note": ""}})
        project = r.json()
        wait_until(lambda: client.get(f"/api/jobs/{project['last_job_id']}").json()["status"] == "succeeded"
                   or None, timeout=15)
        clip = client.get(f"/api/projects/{project['id']}/clips").json()[0]
        before = client.get(f"/api/clips/{clip['id']}").json()["reframe"]
        r = client.post(f"/api/clips/{clip['id']}/smart-reframe")
        assert r.status_code == 200, r.text
        assert r.json()["method"] == "smart" and r.json()["keyframes"]
        assert client.get(f"/api/clips/{clip['id']}").json()["reframe"] == before  # not saved
        assert client.post("/api/clips/nope/smart-reframe").status_code == 404


def _cut_track(turns, seconds: float = 12.0, cut_at: float = 5.0) -> SpeakerTrack:
    """Like ``_track`` but the source switches camera at ``cut_at``: both faces jump to other places of the frame."""
    n = int(seconds * FPS)
    other = [PersonBox(person=0, x=0.30, y=0.3, w=0.12, h=0.24), PersonBox(person=1, x=0.62, y=0.3, w=0.12, h=0.24)]
    frames = [[LEFT, RIGHT] if k / FPS < cut_at else other for k in range(n)]
    return SpeakerTrack(start=100.0, end=100.0 + seconds, fps=FPS, frames=frames,
                        turns=[SpeakerTurn(start=100 + a, end=100 + b, voice=v, person=p) for a, b, v, p in turns])


def test_camera_cuts_detects_the_source_switching_camera() -> None:
    assert rf.camera_cuts(_track([]), 100.0, 112.0) == []
    cuts = rf.camera_cuts(_cut_track([]), 100.0, 112.0)
    assert len(cuts) == 1 and cuts[0] == pytest.approx(5.0, abs=0.1)
    # a person who merely walks a little is not a camera cut
    walking = SpeakerTrack(start=100.0, end=102.0, fps=FPS, turns=[],
                           frames=[[PersonBox(person=0, x=0.2 + 0.004 * k, y=0.2, w=0.1, h=0.2)] for k in range(25)])
    assert rf.camera_cuts(walking, 100.0, 102.0) == []


def test_speaker_change_on_a_source_camera_cut_stays_a_cut() -> None:
    track = _cut_track([(0.0, 5.0, 0, 0), (5.0, 12.0, 1, 1)])
    plan = rf.plan_reframe(ReframeMethod.SMART, 100, 112, _visual(), 1920, 1080, AspectRatio.VERTICAL, speakers=track)
    cut = [k for k in plan.keyframes if 4.9 <= k.t <= 5.2]
    assert len(cut) >= 2 and cut[-1].t - cut[0].t < 0.2  # the original video cut: the camera cuts with it


def test_quick_back_and_forth_does_not_make_the_camera_ping_pong() -> None:
    # 0.6 s interjections are absorbed; real turns (2.5 s) each get one glide, never a shake
    track = _track([(0.0, 2.5, 0, 0), (2.5, 2.9, 1, 1), (2.9, 5.4, 0, 0), (5.4, 6.0, 1, 1), (6.0, 8.5, 0, 0),
                    (8.5, 12.0, 1, 1)])
    plan = rf.plan_reframe(ReframeMethod.SMART, 100, 112, _visual(), 1920, 1080, AspectRatio.VERTICAL, speakers=track)
    ts = [k.t for k in plan.keyframes]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)
    xs = [k.x for k in plan.keyframes]
    direction_changes = sum(1 for a, b, c in zip(xs, xs[1:], xs[2:], strict=False) if (b - a) * (c - b) < -1e-9)
    assert direction_changes == 0  # only one move (person 0 -> person 1), no back and forth
    assert xs[-1] > xs[0] + 0.3
