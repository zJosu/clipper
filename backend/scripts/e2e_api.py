"""End-to-end check of the REAL pipeline through the HTTP API (no fakes).

Run from ``backend/``::

    uv run python scripts/e2e_api.py                 # all scenarios, fresh isolated data dir
    uv run python scripts/e2e_api.py local edit      # only some scenarios (cached artifacts are reused)
    uv run python scripts/e2e_api.py --fresh local   # wipe the e2e data dir first (cold timings)

Scenarios (ARCHITECTURE §5/§10, Appendix B):

* ``local``    4-min slice of Tears of Steel → upload → project → pipeline → clips/previews/transcript checks
* ``visual``   3-min slice of Big Buck Bunny (no dialogue) → clips from vision captions / signals
* ``youtube``  probe a CC-BY YouTube video, create the project, cancel during the download → cleanup checks
* ``edit``     PATCH a clip (times, manual keyframes, karaoke_violet) → preview → review → 1080p export →
               ffprobe + burned-subtitle check + sidecars; batch export of 2 clips
* ``restart``  kill -9 the server during transcription, restart → interrupted → resumed, audio not re-extracted
* ``llm``      server started with a non-installed LLM model → needs_attention → continue → signals_only

Opt-in (long-running, not part of the default run):

* ``youtube_full``  whole pipeline on the CC-BY YouTube video (12 min) with Spanish instructions → ≥ 5 clips,
                    sentence-safe boundaries, no overlaps, previews, 1080x1920 export with burned subtitles
* ``long``          ~36-min file (Tears of Steel x3, concat demuxer, stream copy), empty instructions → bounded
                    memory (backend+worker vs Ollama sampled separately per stage), several LLM windows,
                    auto clip count, monotonic progress, total time

The script starts/stops its own ``uvicorn`` (log: ``<data-dir>/server.log``) with ``CLIPPER_DATA_DIR`` pointing
to an isolated directory (default ``<repo>/data/e2e``), samples the RSS of the server process tree and of Ollama,
and prints per-stage timings. Exit code 0 only when every selected scenario passed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402

FFMPEG = get_settings().ffmpeg_bin
FFPROBE = get_settings().ffprobe_bin
TOS = REPO / "test-media" / "tears_of_steel_720p.mov"
BBB = REPO / "test-media" / "big_buck_bunny_720p.mov"
YT_URL = "https://www.youtube.com/watch?v=R6MlUcmOul8"
CC_NOTE = "Tears of Steel / Big Buck Bunny (c) Blender Foundation, licensed CC BY 3.0 (mango.blender.org)"
TERMINAL = {"succeeded", "failed", "cancelled", "needs_attention"}


# =========================================================================== helpers
class CheckFailed(AssertionError):
    pass


def check(cond: Any, message: str) -> None:
    if not cond:
        raise CheckFailed(message)
    print(f"    ok  {message}")


def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def ffprobe(path: Path) -> dict[str, Any]:
    out = run([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]).stdout
    return json.loads(out)


def decodes_cleanly(path: Path) -> bool:
    proc = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True,
                          text=True)
    return proc.returncode == 0 and not proc.stderr.strip()


def make_slice(src: Path, dest: Path, start: float, length: float) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp" + dest.suffix)
    run([FFMPEG, "-v", "error", "-y", "-ss", str(start), "-t", str(length), "-i", str(src), "-map", "0:v:0",
         "-map", "0:a:0?", "-c", "copy", str(tmp)])
    tmp.replace(dest)
    return dest


def proc_tree(root: int) -> list[int]:
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    seen, stack = [], [root]
    while stack:
        pid = stack.pop()
        seen.append(pid)
        stack.extend(children.get(pid, []))
    return seen


def rss_mb(pids: list[int]) -> float:
    if not pids:
        return 0.0
    out = subprocess.run(["ps", "-o", "rss=", "-p", ",".join(map(str, pids))], capture_output=True,
                         text=True).stdout
    return sum(int(x) for x in out.split() if x.isdigit()) / 1024


_FOOTPRINT_RE = __import__("re").compile(r"^\S.* \[(\d+)\]: .*Footprint: ([\d.]+) (KB|MB|GB)")


def footprint_mb(pids: list[int]) -> float:
    """Physical footprint (macOS ``footprint``), which — unlike RSS — includes Metal/GPU buffers of MLX
    (Whisper worker) and Ollama's runner. Falls back to RSS where ``footprint`` is unavailable."""
    if not pids:
        return 0.0
    try:
        out = subprocess.run(["footprint", *map(str, pids)], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return rss_mb(pids)
    total, seen = 0.0, set()
    scale = {"KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}
    for line in out.splitlines():
        m = _FOOTPRINT_RE.match(line)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            total += float(m.group(2)) * scale[m.group(3)]
    return total if seen else rss_mb(pids)


def pids_matching(pattern: str) -> list[int]:
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


# =========================================================================== server management
@dataclass
class Server:
    data_dir: Path
    port: int
    env_overrides: dict[str, str] = field(default_factory=dict)
    proc: subprocess.Popen[bytes] | None = None
    peak_server_mb: float = 0.0
    peak_ollama_mb: float = 0.0
    peak_total_mb: float = 0.0
    _sampler: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, **env: str) -> None:
        self.env_overrides = dict(env)
        full_env = {**os.environ, "CLIPPER_DATA_DIR": str(self.data_dir), "CLIPPER_LOG_JSON": "true",
                    "CLIPPER_PORT": str(self.port), **self.env_overrides}
        log = (self.data_dir / "server.log").open("ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--host", "127.0.0.1"],
            cwd=BACKEND, env=full_env, stdout=log, stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"{self.base}/api/system/health", timeout=2).status_code == 200:
                    break
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited early (code {self.proc.returncode}); see server.log")
            time.sleep(0.3)
        else:
            raise RuntimeError("server did not become healthy in 60 s")
        self._stop.clear()
        self._sampler = threading.Thread(target=self._sample, daemon=True)
        self._sampler.start()
        print(f"  server up on {self.base} (pid {self.proc.pid}) {env or ''}")

    def _sample(self) -> None:
        while not self._stop.is_set() and self.proc and self.proc.poll() is None:
            server = rss_mb(proc_tree(self.proc.pid))
            ollama = rss_mb(pids_matching("ollama"))
            self.peak_server_mb = max(self.peak_server_mb, server)
            self.peak_ollama_mb = max(self.peak_ollama_mb, ollama)
            self.peak_total_mb = max(self.peak_total_mb, server + ollama)
            self._stop.wait(0.5)

    def stop(self, sig: int = signal.SIGTERM) -> None:
        self._stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None


# =========================================================================== API client
class Api:
    def __init__(self, base: str) -> None:
        self.c = httpx.Client(base_url=base, timeout=httpx.Timeout(120.0, connect=5.0))

    def req(self, method: str, url: str, expect: int | tuple[int, ...] = (200, 201), **kw: Any) -> Any:
        for attempt in range(4):
            try:
                r = self.c.request(method, url, **kw)
                break
            except httpx.TransportError as exc:  # e.g. the Mac slept: retry idempotent reads
                if method != "GET" or attempt == 3:
                    raise
                print(f"      (transport error on {url}: {exc}; retrying)")
                time.sleep(2.0)
        ok = (expect,) if isinstance(expect, int) else expect
        if r.status_code not in ok:
            raise CheckFailed(f"{method} {url} → {r.status_code}: {r.text[:800]}")
        if r.status_code == 204 or not r.content:
            return None
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def upload(self, path: Path) -> dict[str, Any]:
        with path.open("rb") as f:
            return self.req("PUT", "/api/uploads", params={"filename": path.name}, content=f,
                            headers={"content-type": "application/octet-stream"})

    def wait_job(self, job_id: str, *, until: set[str] | None = None, timeout: float = 3600,
                 on_poll: Any = None) -> dict[str, Any]:
        until = until or TERMINAL
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            job = self.req("GET", f"/api/jobs/{job_id}")
            line = f"{job['status']:<16} {job['progress']*100:5.1f}%  [{job['current_stage']}] {job['message']}"
            if line != last:
                print(f"      {line}")
                last = line
            if on_poll and on_poll(job):
                return job
            if job["status"] in until:
                return job
            time.sleep(1.0)
        raise CheckFailed(f"job {job_id} did not finish in {timeout} s")


def stage_timings(job: dict[str, Any]) -> list[tuple[str, str, float | None]]:
    from datetime import datetime

    rows = []
    for st in job["stages"]:
        secs = None
        if st.get("started_at") and st.get("finished_at"):
            secs = (datetime.fromisoformat(st["finished_at"]) - datetime.fromisoformat(st["started_at"])
                    ).total_seconds()
        rows.append((st["key"], st["status"], secs))
    return rows


def print_timings(job: dict[str, Any]) -> float:
    total = 0.0
    for key, status, secs in stage_timings(job):
        total += secs or 0.0
        print(f"      {key:<12} {status:<10} {'' if secs is None else f'{secs:7.1f} s'}")
    print(f"      {'TOTAL':<12} {'':<10} {total:7.1f} s")
    return total


def create_upload_project(api: Api, path: Path, instructions: str, **settings: Any) -> dict[str, Any]:
    up = api.upload(path)
    check(up["media_info"] and up["media_info"]["duration"] > 0, f"upload probed ({up['media_info']['duration']:.1f} s)")
    body = {
        "source": {"type": "upload", "upload_id": up["id"]},
        "instructions": instructions,
        "settings": settings,
        "rights_confirmation": {"confirmed": True, "basis": "other", "note": CC_NOTE},
    }
    project = api.req("POST", "/api/projects", json=body, expect=201)
    check(project["last_job"] is not None, "pipeline job enqueued")
    return project


# =========================================================================== scenarios
@dataclass
class State:
    api: Api
    server: Server
    media: Path
    results: dict[str, Any] = field(default_factory=dict)


def verify_project_clips(st: State, project_id: str, *, min_clips: int, speech: bool) -> list[dict[str, Any]]:
    api = st.api
    clips = api.req("GET", f"/api/projects/{project_id}/clips")
    print(f"    {len(clips)} clips:")
    for c in clips:
        s = c["scores"]
        print(f"      #{c['rank']} {c['start']:7.1f}-{c['end']:7.1f} ({c['duration']:4.1f}s) [{c['origin']}] "
              f"overall={s['overall']:.0f} int={s['interest']:.0f} hook={s['hook']:.0f} "
              f"ret={s['retention']:.0f} vis={s['visual_quality']:.0f} | {c['title']}")
    check(len(clips) >= min_clips, f"at least {min_clips} clips ({len(clips)})")
    for c in clips:
        check(c["title"].strip() and c["rationale"].strip(), f"clip {c['rank']} has title + rationale")
        check(c["scores"]["overall"] > 0, f"clip {c['rank']} scored ({c['scores']['overall']:.0f})")
        check(c["preview_url"] and not c["preview_stale"], f"clip {c['rank']} preview rendered and fresh")
        r = api.c.get(c["preview_url"], headers={"Range": "bytes=0-1023"})
        check(r.status_code == 206 and len(r.content) == 1024, f"clip {c['rank']} preview served with HTTP Range")
    # full checks on the first preview file (download it)
    first = clips[0]
    dest = st.media / f"preview_{first['id']}.mp4"
    dest.write_bytes(api.c.get(first["preview_url"]).content)
    info = ffprobe(dest)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = [s for s in info["streams"] if s["codec_type"] == "audio"]
    check((v["width"], v["height"]) == (540, 960), f"preview is 540x960 ({v['width']}x{v['height']})")
    check(v["codec_name"] == "h264" and a and a[0]["codec_name"] == "aac", "preview is H.264 + AAC")
    dur = float(info["format"]["duration"])
    check(abs(dur - first["duration"]) < 0.5, f"preview duration {dur:.2f} ≈ clip {first['duration']:.2f}")
    check(decodes_cleanly(dest), "preview decodes without errors")
    if speech:
        tr = api.req("GET", f"/api/projects/{project_id}/transcript")
        words = [w for seg in tr["segments"] for w in seg.get("words", [])]
        check(tr["segments"] and words, f"transcript: {len(tr['segments'])} segments, {len(words)} words "
                                        f"(lang {tr['language']})")
        check(all(w["end"] >= w["start"] for w in words), "word timestamps are ordered")
        check(any(c["subtitle_track"] and c["subtitle_track"]["cues"] for c in clips), "clips have subtitle cues")
    scenes = api.req("GET", f"/api/projects/{project_id}/scenes")
    wf = api.req("GET", f"/api/projects/{project_id}/waveform")
    check(len(scenes["scenes"]) > 1, f"{len(scenes['scenes'])} scenes")
    check(len(wf["peaks"]) > 100, f"waveform with {len(wf['peaks'])} peaks")
    return clips


def scenario_local(st: State) -> None:
    src = make_slice(TOS, st.media / "tos_60_240.mov", 60, 240)
    project = create_upload_project(st.api, src, "Find the most dramatic and surprising moments")
    job_id = project["last_job"]["id"]
    t0 = time.monotonic()
    job = st.api.wait_job(job_id)
    wall = time.monotonic() - t0
    check(job["status"] == "succeeded", f"pipeline done ({job['status']}: {job.get('error')})")
    print(f"    stage timings (4-min slice, wall {wall:.1f} s):")
    print_timings(job)
    p = st.api.req("GET", f"/api/projects/{project['id']}")
    print(f"    selection_mode={p['selection_mode']} lang={p['transcript_language']} warnings={p['analysis_warnings']}")
    check(p["selection_mode"] == "ai", "AI selection mode (LLM used)")
    clips = verify_project_clips(st, project["id"], min_clips=3, speech=True)
    check_clip_quality(st.api, project["id"], clips, speech=True)
    st.results["local_project"] = project["id"]
    st.results["local_timings"] = stage_timings(job)


def scenario_visual(st: State) -> None:
    if not BBB.is_file():
        print("    SKIP: big_buck_bunny_720p.mov not present")
        return
    src = make_slice(BBB, st.media / "bbb_120_180.mov", 120, 180)
    project = create_upload_project(st.api, src, "")
    job = st.api.wait_job(project["last_job"]["id"])
    check(job["status"] == "succeeded", f"pipeline done ({job['status']}: {job.get('error')})")
    print_timings(job)
    p = st.api.req("GET", f"/api/projects/{project['id']}")
    print(f"    selection_mode={p['selection_mode']} has_speech={p['has_speech']} warnings={p['analysis_warnings']}")
    clips = verify_project_clips(st, project["id"], min_clips=2, speech=False)
    tr = st.api.req("GET", f"/api/projects/{project['id']}/transcript", expect=(200, 404))
    kept = [seg["text"] for seg in (tr or {}).get("segments", [])] if isinstance(tr, dict) else []
    check(not p["has_speech"] and not kept, f"no hallucinated speech over music ({kept})")
    check_clip_quality(st.api, project["id"], clips, speech=False)
    st.results["visual_clips"] = len(clips)


def scenario_youtube(st: State) -> None:
    api = st.api
    t0 = time.monotonic()
    probe = api.req("POST", "/api/sources/probe", json={"url": YT_URL})
    meta, rights = probe["metadata"], probe["rights"]
    print(f"    probe {time.monotonic() - t0:.1f} s: '{meta['title']}' by {meta['author']} "
          f"{meta['duration']} s {meta['width']}x{meta['height']} license={meta['license']!r}")
    print(f"    rights: kind={rights['license_kind']} claimed={rights.get('claimed_license')} "
          f"reuse={rights['reuse_allowed_by_license']} confirm={rights['requires_user_confirmation']} "
          f"download={rights['download_permitted']} warnings={len(rights['warnings'])}")
    check(meta["video_id"] == "R6MlUcmOul8" and meta["duration"] > 600, "metadata fetched")
    check(rights["requires_user_confirmation"] and rights["download_permitted"], "confirmation required, allowed")
    check(probe["attribution"]["text"], "attribution proposed")
    # creation without confirmation must be refused
    bad = {"source": {"type": "url", "url": YT_URL}, "instructions": "",
           "rights_confirmation": {"confirmed": False, "basis": "creative_commons", "note": ""}}
    r = api.c.post("/api/projects", json=bad)
    check(r.status_code == 403 and r.json()["error"]["code"] == "rights_not_confirmed", "unconfirmed → 403")

    body = {**bad, "rights_confirmation": {"confirmed": True, "basis": "creative_commons", "note": CC_NOTE}}
    project = api.req("POST", "/api/projects", json=body, expect=201)
    job_id = project["last_job"]["id"]
    seen: list[float] = []

    def downloading(job: dict[str, Any]) -> bool:
        imp = next((s for s in job["stages"] if s["key"] == "import"), None)
        if imp and imp["status"] == "running" and imp["progress"] > 0:
            seen.append(imp["progress"])
        return len(seen) >= 3 and seen[-1] > seen[0]

    job = api.wait_job(job_id, on_poll=downloading, timeout=300)
    check(len(seen) >= 3 and seen[-1] > seen[0], f"real download progress {seen[0]:.3f} → {seen[-1]:.3f}")
    children_before = [p for p in proc_tree(st.server.proc.pid) if p != st.server.proc.pid]  # type: ignore[union-attr]
    t_cancel = time.monotonic()
    api.req("POST", f"/api/jobs/{job_id}/cancel")
    job = api.wait_job(job_id, timeout=60)
    print(f"    cancel took {time.monotonic() - t_cancel:.1f} s")
    check(job["status"] == "cancelled", "job cancelled")
    time.sleep(1.5)
    tmp = st.server.data_dir / "tmp" / job_id
    check(not tmp.exists(), "job tmp dir removed")
    media = st.server.data_dir / "media" / project["id"]
    leftovers = [p.name for p in media.glob("source*")] if media.exists() else []
    check(not leftovers, f"no partial download left ({leftovers})")
    alive = [p for p in children_before if p in proc_tree(st.server.proc.pid)]  # type: ignore[union-attr]
    zombies = subprocess.run(["ps", "-A", "-o", "stat=,pid=,command="], capture_output=True, text=True).stdout
    zlines = [ln for ln in zombies.splitlines() if ln.strip().startswith("Z")]
    check(not alive, f"no child process left from the download ({alive})")
    check(not any("ffmpeg" in ln or "yt-dlp" in ln for ln in zlines), "no zombie ffmpeg/yt-dlp processes")
    p = api.req("GET", f"/api/projects/{project['id']}")
    print(f"    project status after cancel: {p['status']}")
    api.req("DELETE", f"/api/projects/{project['id']}", expect=204)


def _pick_clip(clips: list[dict[str, Any]], min_cues: int = 1) -> dict[str, Any]:
    for c in clips:
        if c["subtitle_track"] and len(c["subtitle_track"]["cues"]) >= min_cues:
            return c
    return clips[0]


def scenario_edit(st: State) -> None:
    api = st.api
    pid = st.results.get("local_project")
    if not pid:
        projects = [p for p in api.req("GET", "/api/projects") if p["status"] == "ready" and p["clip_count"] >= 2]
        check(projects, "a processed project exists (run 'local' first)")
        pid = projects[0]["id"]
    clips = api.req("GET", f"/api/projects/{pid}/clips")
    clip = _pick_clip(clips, 3)
    presets = api.req("GET", "/api/subtitles/presets")
    style = presets["karaoke_violet"]
    new_start, new_end = round(clip["start"] + 1.0, 2), round(clip["end"] - 0.5, 2)  # keeps its dialogue
    patch = {
        "start": new_start,
        "end": new_end,
        "reframe": {"method": "manual", "zoom": 1.0,
                    "keyframes": [{"t": 0.0, "x": 0.30, "y": 0.5}, {"t": 8.0, "x": 0.70, "y": 0.5}]},
        "subtitle_style": style,
        "subtitles_enabled": True,
    }
    c = api.req("PATCH", f"/api/clips/{clip['id']}", json=patch)
    check(abs(c["start"] - new_start) < 1e-6 and abs(c["end"] - new_end) < 1e-6, "times updated")
    check(c["reframe"]["method"] == "manual" and len(c["reframe"]["keyframes"]) == 2, "manual keyframes kept")
    check(c["subtitle_style"]["preset"] == "karaoke_violet", "karaoke_violet style set")
    check(c["preview_stale"], "preview marked stale after edit")
    cues = c["subtitle_track"]["cues"] if c["subtitle_track"] else []
    check(cues and cues[0]["start"] >= 0 and cues[-1]["end"] <= new_end - new_start + 0.05,
          f"subtitles rebuilt for the new range ({len(cues)} cues)")

    job = api.req("POST", f"/api/clips/{clip['id']}/preview")
    job = api.wait_job(job["id"])
    check(job["status"] == "succeeded", f"preview job done ({job.get('error')})")
    print_timings(job)
    c = api.req("GET", f"/api/clips/{clip['id']}")
    check(not c["preview_stale"], "preview fresh after re-render")

    r = api.c.post(f"/api/clips/{clip['id']}/export", json={})
    check(r.status_code == 409 and r.json()["error"]["code"] == "not_reviewed", "export refused before review")
    api.req("PATCH", f"/api/clips/{clip['id']}", json={"reviewed": True, "creator_notes": "E2E: reviewed by script"})
    settings = {"aspect_ratio": "9:16", "resolution": "1080p", "burn_subtitles": True}
    job = api.req("POST", f"/api/clips/{clip['id']}/export", json={"settings": settings})
    job = api.wait_job(job["id"])
    check(job["status"] == "succeeded", f"export job done ({job.get('error')})")
    print_timings(job)
    files = [Path(f) for f in job["result"]["files"]]
    print(f"    files: {[f.name for f in files]}")
    mp4 = next(f for f in files if f.suffix == ".mp4")
    for ext in (".srt", ".ass", ".attribution.txt", ".json"):
        check(any(f.name.endswith(ext) and f.is_file() for f in files), f"sidecar {ext} exists")
    info = ffprobe(mp4)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    check((v["width"], v["height"]) == (1080, 1920), f"export 1080x1920 ({v['width']}x{v['height']})")
    check(v["codec_name"] == "h264" and v["pix_fmt"] == "yuv420p" and a["codec_name"] == "aac",
          "H.264 yuv420p + AAC")
    dur = float(info["format"]["duration"])
    check(abs(dur - (new_end - new_start)) < 0.2, f"duration {dur:.2f} s")
    check(decodes_cleanly(mp4), "export decodes without errors")
    attribution = next(f for f in files if f.name.endswith(".attribution.txt")).read_text()
    # local upload with basis "other": the user's rights note carries the CC BY credit into the proposal
    check(f"Rights: {CC_NOTE}" in attribution, "attribution includes the declared rights note (author + license)")
    srt = next(f for f in files if f.suffix == ".srt").read_text()
    check("-->" in srt, "SRT has cues")
    check_burned_subtitles(st, mp4, c, new_start)
    r = api.c.get(f"/api/media/clips/{clip['id']}/export")
    check(r.status_code == 200 and "attachment" in r.headers.get("content-disposition", ""), "export downloadable")

    # batch export of 2 clips
    others = [x for x in clips if x["id"] != clip["id"]][:1]
    ids = [clip["id"], *(o["id"] for o in others)]
    for o in others:
        api.req("PATCH", f"/api/clips/{o['id']}", json={"reviewed": True})
    job = api.req("POST", "/api/exports/batch", json={"clip_ids": ids, "settings": {"resolution": "720p"}})
    job = api.wait_job(job["id"])
    check(job["status"] == "succeeded", f"batch export done ({job.get('error')})")
    print_timings(job)
    vids = [Path(f) for f in job["result"]["files"] if f.endswith(".mp4")]
    check(len(vids) == len(ids), f"{len(vids)} videos exported in batch")
    for vpath in vids:
        vs = next(s for s in ffprobe(vpath)["streams"] if s["codec_type"] == "video")
        check((vs["width"], vs["height"]) == (720, 1280), f"{vpath.name}: 720x1280")


def check_burned_subtitles(st: State, mp4: Path, clip: dict[str, Any], clip_start: float) -> None:
    """Compare an exported frame (with a cue on screen) with the same crop rendered straight from the source."""
    import numpy as np

    from app.schemas.editing import ReframePlan
    from app.services.reframing import crop_at

    cues = clip["subtitle_track"]["cues"]
    p = st.api.req("GET", f"/api/projects/{clip['project_id']}")
    mi = p["media_info"]
    src_w, src_h = mi["width"], mi["height"]
    plan = ReframePlan.model_validate(clip["reframe"])

    def crop_motion(t: float) -> float:  # px the (smart) crop moves around t: a frame of offset must not matter
        a, b = crop_at(plan, src_w, src_h, 9, 16, t - 0.3), crop_at(plan, src_w, src_h, 9, 16, t + 0.3)
        return abs(a.x - b.x) + abs(a.y - b.y)

    # a time inside a cue where the crop is static, preferring long cues (fallback: longest cue midpoint)
    samples = [(crop_motion(q["start"] + f * (q["end"] - q["start"])), -(q["end"] - q["start"]),
                q["start"] + f * (q["end"] - q["start"])) for q in cues for f in (0.3, 0.5, 0.7)]
    t = min(samples)[2]
    box = crop_at(plan, src_w, src_h, 9, 16, t)
    w, h = 1080, 1920

    def grab(args: list[str]) -> Any:
        raw = subprocess.run([FFMPEG, "-v", "error", *args, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray",
                              "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, dtype=np.uint8).reshape(h, w).astype(np.float32)

    exported = grab(["-ss", f"{t:.3f}", "-i", str(mp4), "-vf", f"scale={w}:{h}"])
    reference = grab(["-ss", f"{clip_start + t:.3f}", "-i", mi["path"], "-vf",
                      f"crop={box.w}:{box.h}:{box.x}:{box.y},scale={w}:{h}"])
    diff = np.abs(exported - reference)
    band_c = clip["subtitle_style"]["position_y"]
    band = diff[int(h * (band_c - 0.07)):int(h * (band_c + 0.07))]
    rest = diff[: int(h * 0.45)]
    # glyph pixels differ strongly from the clean reference; a short cue covers only ~1 % of the band, so count
    # strongly-differing pixels instead of averaging the whole band
    band_frac, rest_frac = float((band > 80).mean()), float((rest > 80).mean())
    print(f"    subtitle check at t={t:.2f}s: band diff {band.mean():.1f} vs top diff {rest.mean():.1f}; "
          f"pixels >80: band {band_frac:.2%} vs top {rest_frac:.2%}")
    check(band_frac >= 0.004 and band_frac > 4 * rest_frac, "subtitles burned in the subtitle band (frame diff)")
    check(rest.mean() < 12, "picture outside the band matches the manual crop")


def scenario_restart(st: State) -> None:
    api, server = st.api, st.server
    src = make_slice(TOS, st.media / "tos_330_150.mov", 330, 150)
    for old in api.req("GET", "/api/projects", params={"q": src.stem}):  # cold cache on re-runs
        api.req("DELETE", f"/api/projects/{old['id']}", expect=204)
    project = create_upload_project(api, src, "Find the most dramatic moments")
    job_id = project["last_job"]["id"]

    def transcribing(job: dict[str, Any]) -> bool:
        tr = next((s for s in job["stages"] if s["key"] == "transcribe"), None)
        return bool(tr and tr["status"] == "running")

    api.wait_job(job_id, on_poll=transcribing, timeout=600)
    time.sleep(2.0)
    p = api.req("GET", f"/api/projects/{project['id']}")
    wav = server.data_dir / "cache" / p_media_key(server, project["id"]) / "audio_16k.wav"
    check(wav.is_file(), "audio extracted before the crash")
    wav_mtime = wav.stat().st_mtime_ns
    workers_before = pids_matching("app.services.transcription_worker")
    print(f"    killing server (SIGKILL) during transcription; workers={workers_before}")
    server.stop(signal.SIGKILL)
    time.sleep(3.0)
    orphans = [w for w in workers_before if w in pids_matching("app.services.transcription_worker")]
    check(not orphans, f"whisper worker exited with its parent ({orphans})")
    server.start()
    job = api.req("GET", f"/api/jobs/{job_id}")
    print(f"    after restart: {job['status']} [{job['current_stage']}]")
    job = api.wait_job(job_id)
    check(job["status"] == "succeeded", f"resumed job finished ({job['status']}: {job.get('error')})")
    audio_stage = next(s for s in job["stages"] if s["key"] == "audio")
    print(f"    audio stage after resume: {audio_stage['status']} '{audio_stage['message']}'")
    check(wav.stat().st_mtime_ns == wav_mtime, "audio WAV not re-extracted (same mtime)")
    logs = (server.data_dir / "server.log").read_text(errors="replace")
    check(f'"msg": "recovered job", "job_id": "{job_id}"' in logs, "startup recovery requeued the interrupted job")
    print_timings(job)
    clips = api.req("GET", f"/api/projects/{project['id']}/clips")
    check(clips and all(c["preview_url"] for c in clips), f"{len(clips)} clips with previews after resume")
    # delete the project (and its cache) so the scenario can be re-run with a cold transcription
    api.req("DELETE", f"/api/projects/{project['id']}", expect=204)
    check(not wav.parent.exists(), "project deletion removed its unshared cache")
    _ = p


def p_media_key(server: Server, project_id: str) -> str:
    r = httpx.get(f"{server.base}/api/projects/{project_id}").json()
    if r.get("metadata") is None:
        raise CheckFailed("project has no metadata yet")
    import sqlite3

    con = sqlite3.connect(server.data_dir / "clipper.db")
    try:
        row = con.execute("select media_key from projects where id=?", (project_id,)).fetchone()
    finally:
        con.close()
    if not row or not row[0]:
        raise CheckFailed("media_key not set")
    return str(row[0])


def scenario_llm(st: State) -> None:
    api, server = st.api, st.server
    server.stop()
    server.start(CLIPPER_LLM_MODEL="e2e-missing-model:1b")
    try:
        src = make_slice(TOS, st.media / "tos_60_240.mov", 60, 240)
        project = create_upload_project(api, src, "Find the most dramatic and surprising moments")
        job = api.wait_job(project["last_job"]["id"])
        check(job["status"] == "needs_attention", f"job needs attention ({job['status']})")
        err = job["error"] or {}
        print(f"    error: {err.get('code')} — {err.get('message')}")
        check(err.get("code") in ("model_not_installed", "llm_unavailable") and err.get("recoverable"),
              "recoverable LLM error")
        api.req("POST", f"/api/jobs/{job['id']}/continue")
        job = api.wait_job(job["id"])
        check(job["status"] == "succeeded", f"continued job done ({job.get('error')})")
        print_timings(job)
        p = api.req("GET", f"/api/projects/{project['id']}")
        check(p["selection_mode"] == "signals_only", f"selection_mode={p['selection_mode']}")
        clips = api.req("GET", f"/api/projects/{project['id']}/clips")
        check(clips and all(c["preview_url"] for c in clips), f"{len(clips)} signals-only clips with previews")
    finally:
        server.stop()
        server.start()

# =========================================================================== quality checks (shared)
class JobWatch:
    """``wait_job`` hook: records global progress (must never go back) and memory footprint per stage."""

    def __init__(self, server: Server) -> None:
        self.server = server
        self.progress: list[float] = []
        self.regressions: list[tuple[float, float, str]] = []
        self.stage_mem: dict[str, tuple[float, float]] = {}  # stage → (peak backend+worker MB, peak ollama MB)
        self.stage_order: list[str] = []

    def __call__(self, job: dict[str, Any]) -> bool:
        p = float(job["progress"])
        if job["status"] in ("running", "queued", "succeeded") and self.progress and p < self.progress[-1] - 1e-6:
            self.regressions.append((self.progress[-1], p, str(job["current_stage"])))
        self.progress.append(p)
        stage = str(job["current_stage"] or job["status"])
        if self.server.proc is not None:
            backend = footprint_mb(proc_tree(self.server.proc.pid))
            ollama = footprint_mb(pids_matching("ollama"))
            old = self.stage_mem.get(stage, (0.0, 0.0))
            self.stage_mem[stage] = (max(old[0], backend), max(old[1], ollama))
            if stage not in self.stage_order:
                self.stage_order.append(stage)
        return False

    def report(self) -> None:
        print("    peak memory footprint per stage (backend tree incl. Whisper worker / FFmpeg | Ollama):")
        for stage in self.stage_order:
            b, o = self.stage_mem[stage]
            print(f"      {stage:<12} {b:7.0f} MB | {o:7.0f} MB")
        check(not self.regressions, f"global progress is monotonic ({len(self.progress)} polls, "
                                    f"regressions={self.regressions[:3]})")


def check_clip_quality(api: Api, project_id: str, clips: list[dict[str, Any]], *, speech: bool) -> None:
    """No overlaps > 1 s; with speech: no clip starts/ends inside a word or a sentence; subtitles of
    speech-less videos are empty (no hallucinated cues)."""
    from app.schemas.analysis import Transcript
    from app.services.selection import MAX_OVERLAP_S, WordIndex

    spans = sorted((c["start"], c["end"]) for c in clips)
    worst = 0.0
    for i, a in enumerate(spans):
        for b in spans[i + 1:]:
            worst = max(worst, min(a[1], b[1]) - max(a[0], b[0]))
    check(worst <= MAX_OVERLAP_S + 1e-6, f"no clips overlap by more than {MAX_OVERLAP_S:.0f} s (max {worst:.2f} s)")
    if not speech:
        cues = sum(len((c["subtitle_track"] or {}).get("cues", [])) for c in clips)
        check(cues == 0, f"no subtitle cues in a speech-less video ({cues})")
        return
    tr = Transcript.model_validate(api.req("GET", f"/api/projects/{project_id}/transcript"))
    wi = WordIndex.build(tr)
    bad: list[str] = []
    for c in clips:
        for label, t in (("start", c["start"]), ("end", c["end"])):
            if wi.word_containing(t) is not None:
                bad.append(f"#{c['rank']} {label} {t:.2f} inside a word")
            elif wi.inside_sentence(t) and wi.any_in(t - 1.0, t + 1.0):
                bad.append(f"#{c['rank']} {label} {t:.2f} inside a sentence")
    check(not bad, f"clip boundaries never cut words/sentences {bad[:4]}")


def export_with_subtitles(st: State, clip: dict[str, Any]) -> None:
    api = st.api
    api.req("PATCH", f"/api/clips/{clip['id']}", json={"reviewed": True, "subtitles_enabled": True})
    job = api.req("POST", f"/api/clips/{clip['id']}/export",
                  json={"settings": {"aspect_ratio": "9:16", "resolution": "1080p", "burn_subtitles": True}})
    job = api.wait_job(job["id"])
    check(job["status"] == "succeeded", f"export job done ({job.get('error')})")
    print_timings(job)
    files = [Path(f) for f in job["result"]["files"]]
    mp4 = next(f for f in files if f.suffix == ".mp4")
    info = ffprobe(mp4)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    check((v["width"], v["height"]) == (1080, 1920), f"export 1080x1920 ({v['width']}x{v['height']})")
    check(decodes_cleanly(mp4), "export decodes without errors")
    srt = next(f for f in files if f.suffix == ".srt").read_text()
    check(srt.count("-->") >= 1, f"SRT with {srt.count('-->')} cues")
    c = api.req("GET", f"/api/clips/{clip['id']}")
    check_burned_subtitles(st, mp4, c, c["start"])


YT_INSTRUCTIONS = "Busca los momentos más espectaculares y las frases más impactantes"


def scenario_youtube_full(st: State) -> None:
    api = st.api
    body = {"source": {"type": "url", "url": YT_URL}, "instructions": YT_INSTRUCTIONS,
            "rights_confirmation": {"confirmed": True, "basis": "creative_commons",
                                    "note": "CC BY declared by the uploader on YouTube (E2E quality test)"}}
    project = api.req("POST", "/api/projects", json=body, expect=201)
    watch = JobWatch(st.server)
    t0 = time.monotonic()
    job = api.wait_job(project["last_job"]["id"], on_poll=watch, timeout=4 * 3600)
    wall = time.monotonic() - t0
    check(job["status"] == "succeeded", f"pipeline done ({job['status']}: {job.get('error')})")
    print(f"    stage timings (YouTube 12 min, wall {wall:.1f} s):")
    print_timings(job)
    watch.report()
    p = api.req("GET", f"/api/projects/{project['id']}")
    print(f"    selection_mode={p['selection_mode']} lang={p['transcript_language']} has_speech={p['has_speech']} "
          f"warnings={p['analysis_warnings']}")
    check(p["selection_mode"] == "ai", "AI selection mode (LLM used)")
    clips = verify_project_clips(st, project["id"], min_clips=5, speech=bool(p["has_speech"]))
    check_clip_quality(api, project["id"], clips, speech=bool(p["has_speech"]))
    for c in clips:
        print(f"      #{c['rank']} «{c['transcript_excerpt'][:110]}»")
    export_with_subtitles(st, _pick_clip(clips, 3))
    st.results["youtube_full"] = {"project": project["id"], "timings": stage_timings(job), "wall": wall}


def make_concat(src: Path, dest: Path, times: int) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{src}'\n" for _ in range(times)))
    tmp = dest.with_suffix(".tmp" + dest.suffix)
    run([FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0:v:0",
         "-map", "0:a:0?", "-c", "copy", str(tmp)])
    tmp.replace(dest)
    lst.unlink(missing_ok=True)
    return dest


def scenario_long(st: State) -> None:
    api = st.api
    src = make_concat(TOS, st.media / "tos_x3.mov", 3)
    dur = float(ffprobe(src)["format"]["duration"])
    check(dur > 30 * 60, f"concatenated source is {dur / 60:.1f} min")
    log_path = st.server.data_dir / "server.log"
    log_offset = log_path.stat().st_size if log_path.is_file() else 0
    project = create_upload_project(api, src, "")
    watch = JobWatch(st.server)
    t0 = time.monotonic()
    job = api.wait_job(project["last_job"]["id"], on_poll=watch, timeout=4 * 3600)
    wall = time.monotonic() - t0
    check(job["status"] == "succeeded", f"pipeline done ({job['status']}: {job.get('error')})")
    print(f"    stage timings ({dur / 60:.1f} min, wall {wall:.1f} s = {wall / dur:.2f}x realtime):")
    print_timings(job)
    watch.report()
    peak_backend = max(b for b, _ in watch.stage_mem.values())
    check(peak_backend < 4096, f"backend + worker memory bounded ({peak_backend:.0f} MB < 4 GB)")
    with log_path.open("rb") as f:
        f.seek(log_offset)
        lines = f.read().decode(errors="replace").splitlines()
    windows = [json.loads(ln) for ln in lines if '"llm window analysed"' in ln]
    check(len(windows) >= 2, f"{len(windows)} LLM windows analysed: "
                             f"{[(w.get('start'), w.get('end'), w.get('moments'), w.get('seconds')) for w in windows]}")
    p = api.req("GET", f"/api/projects/{project['id']}")
    print(f"    selection_mode={p['selection_mode']} lang={p['transcript_language']} warnings={p['analysis_warnings']}")
    clips = verify_project_clips(st, project["id"], min_clips=5, speech=True)
    check(len(clips) <= 12, f"auto clip count within [5, 12] ({len(clips)})")
    check_clip_quality(api, project["id"], clips, speech=True)
    st.results["long"] = {"project": project["id"], "timings": stage_timings(job), "wall": wall}


OPT_IN = {
    "youtube_full": scenario_youtube_full,
    "long": scenario_long,
}


SCENARIOS = {
    "local": scenario_local,
    "visual": scenario_visual,
    "youtube": scenario_youtube,
    "edit": scenario_edit,
    "restart": scenario_restart,
    "llm": scenario_llm,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenarios", nargs="*", default=list(SCENARIOS),
                    help=f"subset of {list(SCENARIOS)} and/or opt-in {list(OPT_IN)}")
    ap.add_argument("--data-dir", type=Path, default=REPO / "data" / "e2e")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--media-dir", type=Path, default=None,
                    help="where sliced/concatenated test media is cached (default: <data-dir>/../e2e-media)")
    ap.add_argument("--fresh", action="store_true", help="wipe the e2e data dir (keeps sliced media)")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]

    unknown = [s for s in args.scenarios if s not in SCENARIOS and s not in OPT_IN]
    if unknown:
        ap.error(f"unknown scenarios {unknown}; choose from {list(SCENARIOS) + list(OPT_IN)}")
    data_dir: Path = args.data_dir.resolve()
    media: Path = (args.media_dir or data_dir.parent / "e2e-media").resolve()
    if args.fresh and data_dir.exists():
        for child in data_dir.iterdir():
            if child == media or media.is_relative_to(child):
                continue  # media cache nested in the data dir survives --fresh
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    data_dir.mkdir(parents=True, exist_ok=True)
    media.mkdir(parents=True, exist_ok=True)

    server = Server(data_dir=data_dir, port=args.port)
    server.start()
    st = State(api=Api(server.base), server=server, media=media)
    caps = st.api.req("GET", "/api/system/capabilities")
    print(f"  capabilities: ffmpeg={caps['ffmpeg_ok']} libass={caps['has_libass']} vt={caps['has_videotoolbox']} "
          f"ollama={caps['ollama_reachable']} llm={caps['llm']['installed']} whisper={caps['whisper']['installed']}")
    failures: list[str] = []
    try:
        for name in args.scenarios:
            print(f"\n=== {name}")
            t0 = time.monotonic()
            try:
                (SCENARIOS.get(name) or OPT_IN[name])(st)
                print(f"  PASS {name} ({time.monotonic() - t0:.1f} s)")
            except Exception as exc:
                failures.append(name)
                print(f"  FAIL {name}: {type(exc).__name__}: {exc}")
    finally:
        server.stop()
    print(f"\npeak RSS: server tree {server.peak_server_mb:.0f} MB, ollama {server.peak_ollama_mb:.0f} MB, "
          f"combined {server.peak_total_mb:.0f} MB")
    print("FAILED: " + ", ".join(failures) if failures else "ALL PASSED")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
