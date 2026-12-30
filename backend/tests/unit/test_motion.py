"""Motion graphics layer: payload / cache key, keyword placement and cleaning, AI generation (fake LLM) with its
fallback, the FFmpeg overlay, PATCH, suggest-motion and the editor template endpoints. HyperFrames itself never
runs here (tests/app_fakes.py stubs ``render_overlay``)."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError, ErrorCode
from app.main import create_app
from app.schemas.analysis import Word
from app.schemas.common import ReframeMethod
from app.schemas.composition import ClipSegment, MotionKeyword, MotionSpec
from app.schemas.editing import ReframePlan, RenderSpec
from app.services import motion
from app.services import rendering as rd

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

CONFIRM = {"confirmed": True, "basis": "own_content", "note": ""}


def _item(n: int = 40, step: float = 1.0, *, earliest: float = 2.5, words: list[str] | None = None
          ) -> motion.MotionInput:
    texts = words or [f"w{i}" for i in range(n)]
    return motion.MotionInput(clip_id="c1", title="T", duration=len(texts) * step, earliest=earliest,
                              words=tuple((t, i * step, i * step + 0.4) for i, t in enumerate(texts)))


def _kw(t: float, text: str = "BIG", duration: float = 1.2) -> MotionKeyword:
    return MotionKeyword(id=f"k{t}", t=t, duration=duration, text=text)


# --------------------------------------------------------------------------- schema
def test_motion_spec_visible_and_validation() -> None:
    assert MotionSpec().visible  # progress bar on by default
    assert not MotionSpec(enabled=False).visible
    assert not MotionSpec(progress_bar=False).visible
    assert MotionSpec(progress_bar=False, cta="Follow").visible
    assert not MotionSpec(progress_bar=False, cta="  ").visible
    assert MotionSpec(progress_bar=False, keywords=[_kw(3)]).visible
    for bad in ({"accent": "red"}, {"accent": "#FFF"}, {"style": "wild"}, {"cta": "x" * 49}):
        with pytest.raises(ValueError):
            MotionSpec(**bad)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- payload and cache key
def test_render_payload_drops_late_keywords_and_sorts() -> None:
    spec = MotionSpec(keywords=[_kw(8, "B"), _kw(3, "A", 1.23456), _kw(30, "LATE")], cta="  Follow  ")
    p = motion.render_payload(spec, 20.0)
    assert [k["text"] for k in p["keywords"]] == ["A", "B"]
    assert p["keywords"][0]["duration"] == 1.235
    assert p["cta"] == "Follow" and p["duration"] == 20.0 and p["style"] == "pop"
    assert motion.render_payload(MotionSpec(cta=" "), 5)["cta"] is None


def test_fps_arg() -> None:
    assert motion.fps_arg(30) == "30"
    assert motion.fps_arg(30.0000001) == "30"
    assert motion.fps_arg(29.97) == "30000/1001"
    assert motion.fps_arg(23.976) == "24000/1001"
    assert motion.fps_arg(30000 / 1001) == "30000/1001"
    assert motion.fps_arg(12.5) == "25/2"


def test_overlay_path_is_stable_and_content_addressed(tmp_path: Path) -> None:
    spec = MotionSpec(keywords=[_kw(3)])
    a = motion.overlay_path(tmp_path, "preview", spec, 20, 540, 960, 30)
    assert a == motion.overlay_path(tmp_path, "preview", spec.model_copy(), 20, 540, 960, 30)
    assert a.name.startswith("motion_preview_") and a.suffix == ".mov" and a.parent == tmp_path
    others = {
        motion.overlay_path(tmp_path, "preview", spec, 21, 540, 960, 30),
        motion.overlay_path(tmp_path, "preview", spec, 20, 1080, 1920, 30),
        motion.overlay_path(tmp_path, "preview", spec, 20, 540, 960, 29.97),
        motion.overlay_path(tmp_path, "preview", spec.model_copy(update={"style": "neon"}), 20, 540, 960, 30),
        motion.overlay_path(tmp_path, "export", spec, 20, 540, 960, 30),
    }
    assert a not in others and len(others) == 5
    # keyword ids / origins do not change the pixels
    renamed = spec.model_copy(update={"keywords": [spec.keywords[0].model_copy(update={"id": "other"})]})
    assert motion.overlay_path(tmp_path, "preview", renamed, 20, 540, 960, 30) == a


def test_template_placeholders() -> None:
    html = motion.editor_template_html(540, 960)
    assert "__W__" not in html and "__H__" not in html and "__DURATION__" not in html
    assert 'data-width="540"' in html and 'data-height="960"' in html
    assert "Apple Color Emoji" not in html  # HyperFrames would inline a >100 MB font


def test_font_file_whitelist() -> None:
    assert motion.font_file("Inter-ExtraBold.ttf") is not None
    assert motion.font_file("../../etc/passwd") is None
    assert motion.font_file("Inter-Regular.ttf") is None


def test_require_available_raises_recoverable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(motion, "availability", lambda: (False, "Node.js was not found"))
    with pytest.raises(AppError) as exc:
        motion.require_available()
    assert exc.value.code == ErrorCode.MOTION_UNAVAILABLE and exc.value.recoverable


# --------------------------------------------------------------------------- cleaning
def test_clean_helpers() -> None:
    assert motion.clean_emoji("🔥 fire") == "🔥"
    assert motion.clean_emoji("no emoji") is None
    assert motion.clean_emoji(None) is None
    assert motion.clean_keyword_text('"one million dollars today!" 💰') == "one million dollars"
    assert len(motion.clean_keyword_text("a" * 60)) == 28
    assert motion.clean_cta("Follow for part 2 👇 #fyp") == "Follow for part 2"
    assert motion.clean_cta("  ") is None
    assert motion.clean_cta(None) is None


# --------------------------------------------------------------------------- placement
def test_place_keywords_invariants() -> None:
    item = _item(60)
    picks = [(i, f"word {i}", "🔥") for i in range(0, 60, 2)] + [(4, "WORD 4", None), (999, "out", None)]
    kws = motion.place_keywords(item, picks, cta=True)
    assert 2 <= len(kws) <= motion.max_keywords(item.duration)
    assert all(k.origin == "ai" and k.emoji == "🔥" for k in kws)
    assert kws[0].t >= item.earliest - motion.KEYWORD_LEAD_S
    for a, b in itertools.pairwise(kws):
        assert b.t >= a.t + a.duration + motion.KEYWORD_GAP_S - 1e-6
    latest = item.duration - (2.5 + 0.2)
    assert all(k.t + k.duration <= latest + 1e-6 for k in kws)
    assert len({k.text.casefold() for k in kws}) == len(kws)
    assert all(motion.KEYWORD_MIN_S <= k.duration <= motion.KEYWORD_MAX_S for k in kws)


def test_place_keywords_skips_duplicates_and_hook_period() -> None:
    item = _item(40, earliest=6.0)
    kws = motion.place_keywords(item, [(1, "early", None), (10, "Same", None), (20, "same", None),
                                       (30, "other", None)], cta=False)
    assert [k.text for k in kws] == ["Same", "other"]


def test_fallback_picks_use_numbers_and_strong_words() -> None:
    texts = ["so"] * 40
    texts[10], texts[22], texts[30] = "1000", "incredible", "wow!"
    item = _item(words=texts)
    picked = {i for i, _t, _e in motion.fallback_picks(item)}
    assert 10 in picked and 30 in picked
    spec = motion.fallback_motion(item)
    assert spec.keywords and spec.keywords[0].text == "1000" and spec.cta is None


# --------------------------------------------------------------------------- generation
class FakeLLM:
    def __init__(self, reply: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.reply = reply or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], **kw: Any
                        ) -> dict[str, Any]:
        self.calls.append({"user": user, "schema": schema, **kw})
        if self.error:
            raise self.error
        return self.reply


async def test_generate_motion_one_request_and_parsing() -> None:
    a, b = _item(40), _item(30)
    b = motion.MotionInput(**{**b.__dict__, "clip_id": "c2"})
    llm = FakeLLM({"clips": [
        {"id": "c1", "keywords": [{"word": 10, "text": "Huge news!", "emoji": "🚀 yes"},
                                  {"word": "x", "text": "bad", "emoji": ""}], "cta": "Follow for part 2 👇"},
        {"id": "C9", "keywords": [{"word": 3, "text": "ghost", "emoji": "👻"}], "cta": ""},
    ]})
    base = MotionSpec(style="neon", accent="#00E5FF")
    out = await motion.generate_motion([a, b], "en", llm, "m", base=base)
    assert len(llm.calls) == 1
    call = llm.calls[0]
    assert "[C1]" in call["user"] and "[C2]" in call["user"] and "10:w10" in call["user"]
    assert "0:w0" not in call["user"]  # words under the hook are not offered
    assert call["schema"]["properties"]["clips"]["items"]["properties"]["id"]["enum"] == ["C1", "C2"]
    c1 = out["c1"]
    assert c1.style == "neon" and c1.accent == "#00E5FF" and c1.cta == "Follow for part 2"
    assert [(k.text, k.emoji) for k in c1.keywords] == [("Huge news!", "🚀")]
    assert out["c2"].cta is None  # skipped by the model → measured fallback (no CTA invented)


async def test_generate_motion_fallbacks() -> None:
    item = _item(words=["so"] * 10 + ["1000"] + ["so"] * 29)
    no_llm = await motion.generate_motion([item], "en", None, None)
    assert [k.text for k in no_llm["c1"].keywords] == ["1000"]

    broken = FakeLLM(error=AppError(ErrorCode.LLM_UNAVAILABLE, "down", recoverable=True))
    assert (await motion.generate_motion([item], "en", broken, "m"))["c1"].keywords[0].text == "1000"
    with pytest.raises(AppError):
        await motion.generate_motion([item], "en", broken, "m", fallback_on_error=False)
    cancelled = FakeLLM(error=AppError(ErrorCode.CANCELLED, "stop"))
    with pytest.raises(AppError):
        await motion.generate_motion([item], "en", cancelled, "m")

    empty = FakeLLM({"clips": [{"id": "C1", "keywords": [], "cta": "Follow"}]})
    spec = (await motion.generate_motion([item], "en", empty, "m"))["c1"]
    assert spec.cta == "Follow" and [k.text for k in spec.keywords] == ["1000"]


def test_motion_input_maps_words_to_output_time() -> None:
    segs = [ClipSegment(id="s1", start=10, end=20), ClipSegment(id="s2", start=30, end=35)]
    words = [Word(text="a", start=11, end=11.5), Word(text="b", start=25, end=25.5),
             Word(text="c", start=31, end=31.4), Word(text=" ", start=32, end=32.1)]
    item = motion.motion_input("c", "t", segs, words, hook_end=3.0)
    assert item.duration == pytest.approx(15)
    assert [(w, round(s, 2)) for w, s, _e in item.words] == [("a", 1.0), ("c", 11.0)]
    assert item.earliest == pytest.approx(3.3)
    assert motion.motion_input("c", "t", segs, words).earliest == motion.DEFAULT_HOOK_S


# --------------------------------------------------------------------------- render graph
def _spec(**kw: object) -> RenderSpec:
    base: dict[str, object] = dict(
        source_path="/src/video.mp4", source_width=1920, source_height=1080, source_fps=24,
        source_has_audio=True, start=0, end=10, output_path="/out/clip.mp4", out_width=1080,
        out_height=1920, fps=30, reframe=ReframePlan(method=ReframeMethod.CENTER), encoder="h264_videotoolbox",
    )
    base.update(kw)
    return RenderSpec(**base)  # type: ignore[arg-type]


def test_overlay_in_render_graph(tmp_path: Path) -> None:
    layer = tmp_path / "motion_export_abc.mov"
    layer.write_bytes(b"x")
    wm = tmp_path / "wm.png"
    wm.write_bytes(b"x")
    args = rd.build_render_args(_spec(motion_path=str(layer), watermark_path=str(wm)))
    fc = args[args.index("-filter_complex") + 1]
    assert args[args.index(str(layer)) - 1] == "-i"
    assert "[1:v]setpts=PTS-STARTPTS[mo]" in fc
    assert "[mo]overlay=x=0:y=0:format=auto:eof_action=pass" in fc
    assert fc.index("[mo]overlay") < fc.index("[2:v]")  # watermark drawn on top of the layer
    assert "[mo]" not in rd.build_render_args(_spec())[-1]

    with pytest.raises(AppError) as exc:
        rd.build_render_args(_spec(motion_path=str(tmp_path / "missing.mov")))
    assert exc.value.code == ErrorCode.NOT_FOUND


def test_spec_hash_follows_motion_path(tmp_path: Path) -> None:
    a, b = tmp_path / "motion_preview_a.mov", tmp_path / "motion_preview_b.mov"
    a.write_bytes(b"x")
    b.write_bytes(b"y")
    h = rd.spec_hash(_spec(motion_path=str(a)))
    assert h != rd.spec_hash(_spec())
    assert h != rd.spec_hash(_spec(motion_path=str(b)))
    a.write_bytes(b"rewritten")  # same content key → same hash (no file signature)
    assert h == rd.spec_hash(_spec(motion_path=str(a)))


# --------------------------------------------------------------------------- API
@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    from app.services import publish as svc_publish

    fake = FakeLLM({"clips": [{"id": "C1", "keywords": [{"word": 6, "text": "Big moment", "emoji": "🔥"}],
                               "cta": "Follow for more"}]})

    async def ensure_model(model: str, token: Any = None) -> None:
        return None

    fake.ensure_model = ensure_model  # type: ignore[attr-defined]
    monkeypatch.setattr(svc_publish, "make_llm", lambda provider="ollama": fake)
    return fake


@pytest.fixture
def client(app_env: Path, fake_services: FakeState, llm: FakeLLM) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def _clips(client: TestClient, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from tests.app_helpers import wait_until

    r = client.put("/api/uploads", params={"filename": "v.mp4"}, content=b"VIDEO" * 2000,
                   headers={"content-type": "application/octet-stream"})
    body: dict[str, Any] = {"source": {"type": "upload", "upload_id": r.json()["id"]}, "instructions": "",
                            "rights_confirmation": CONFIRM}
    if settings is not None:
        body["settings"] = settings
    r = client.post("/api/projects", json=body)
    assert r.status_code == 201, r.text
    project = r.json()
    wait_until(lambda: client.get(f"/api/jobs/{project['last_job_id']}").json()["status"] == "succeeded"
               or None, timeout=15)
    return client.get(f"/api/projects/{project['id']}/clips").json()


def test_pipeline_adds_motion_layer(client: TestClient, fake_services: FakeState) -> None:
    clips = _clips(client)
    assert clips and all(c["motion"] is not None for c in clips)
    for c in clips:
        m = c["motion"]
        assert m["enabled"] and m["progress_bar"] and m["cta"] == "Follow for more"
        assert all(k["origin"] == "ai" and k["t"] >= 3.0 for k in m["keywords"])  # after the hook
    assert fake_services.calls.get("chat_json_motion") == 1  # one request for the whole project


def test_pipeline_without_auto_motion(client: TestClient, fake_services: FakeState) -> None:
    clips = _clips(client, {"auto_motion": False})
    assert all(c["motion"] is None for c in clips)
    assert "chat_json_motion" not in fake_services.calls


def test_patch_motion_set_clear_and_validate(client: TestClient) -> None:
    cid = _clips(client, {"auto_motion": False})[0]["id"]
    spec = {"style": "clean", "accent": "#FF3366", "cta": "Part 2 👇",
            "keywords": [{"id": "k1", "t": 4.0, "text": "WOW", "emoji": "😮"}]}
    r = client.patch(f"/api/clips/{cid}", json={"motion": spec})
    assert r.status_code == 200, r.text
    m = r.json()["motion"]
    assert m["style"] == "clean" and m["keywords"][0]["origin"] == "user" and m["progress_bar"] is True
    assert r.json()["preview_stale"] is True
    assert client.patch(f"/api/clips/{cid}", json={"title": "x"}).json()["motion"]["style"] == "clean"
    for bad in ({"accent": "blue"}, {"keywords": [{"id": "k", "t": -1, "text": "x"}]},
                {"keywords": [{"id": "k", "t": 1, "text": ""}]}):
        assert client.patch(f"/api/clips/{cid}", json={"motion": bad}).status_code == 422
    r = client.patch(f"/api/clips/{cid}", json={"motion": None})
    assert r.status_code == 200 and r.json()["motion"] is None


def test_preview_render_draws_motion_layer(client: TestClient, fake_services: FakeState) -> None:
    from tests.app_helpers import wait_until

    clip = _clips(client)[0]
    before = fake_services.calls.get("motion_render", 0)
    r = client.patch(f"/api/clips/{clip['id']}", json={"motion": {**clip["motion"], "style": "neon"}})
    assert r.json()["preview_stale"] is True
    r = client.post(f"/api/clips/{clip['id']}/preview")
    assert r.status_code in (200, 202), r.text
    job = r.json()
    wait_until(lambda: client.get(f"/api/jobs/{job['id']}").json()["status"] == "succeeded" or None, timeout=15)
    assert fake_services.calls.get("motion_render", 0) == before + 1
    assert client.get(f"/api/clips/{clip['id']}").json()["preview_stale"] is False


def test_suggest_motion(client: TestClient, llm: FakeLLM) -> None:
    cid = _clips(client, {"auto_motion": False})[0]["id"]
    client.patch(f"/api/clips/{cid}", json={"motion": {"enabled": False, "style": "neon", "accent": "#00E5FF"}})
    calls = len(llm.calls)
    r = client.post(f"/api/clips/{cid}/suggest-motion")
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["enabled"] is True and m["style"] == "neon" and m["accent"] == "#00E5FF"
    assert m["cta"] == "Follow for more" and len(llm.calls) == calls + 1
    assert client.get(f"/api/clips/{cid}").json()["motion"]["enabled"] is False  # not saved
    assert client.post("/api/clips/nope/suggest-motion").status_code == 404


def test_motion_template_endpoints(client: TestClient) -> None:
    r = client.get("/api/media/motion/index.html", params={"w": 540, "h": 960})
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'data-width="540"' in r.text and r.headers["cache-control"] == "no-cache"
    assert client.get("/api/media/motion/index.html", params={"w": 5}).status_code == 422
    assert client.get("/api/media/motion/fonts/Inter-Regular.ttf").status_code == 404
    assert client.get("/api/media/motion/fonts/..%2F..%2Fconfig.py").status_code == 404
    if motion.gsap_file().is_file():
        assert client.get("/api/media/motion/gsap.min.js").status_code == 200



def test_template_shrinks_long_keywords_instead_of_breaking_them() -> None:
    html = motion.template_file().read_text(encoding="utf-8")
    assert "function fitWord(" in html and "fitWord(word, style, kw.text)" in html
    assert "overflow-wrap: anywhere" not in html  # a word is never split mid-word
