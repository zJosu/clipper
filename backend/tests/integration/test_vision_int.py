"""Slow test: caption real keyframes with the local multimodal model through Ollama (skipped if unavailable)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from app.config import REPO_DIR, get_settings
from app.core.errors import AppError
from app.services.vision import caption_keyframes, extract_keyframe_pairs

pytestmark = pytest.mark.slow

TOS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"
CAPTION_RE = re.compile(r"^.+ \| people:\d+ \| action:\d{1,2}/10 \| .+$")


async def test_caption_real_keyframes(tmp_path: Path) -> None:
    if not TOS.is_file():
        pytest.skip("test media not available")
    from app.services.llm import LLMClient

    settings = get_settings()
    model = settings.vision_model or settings.llm_model
    llm = LLMClient(settings.ollama_url, 300.0)
    try:
        await llm.ensure_model(model)
    except AppError as exc:
        pytest.skip(f"Ollama/model not available: {exc.message}")
    subprocess.run([settings.ffmpeg_bin, "-v", "error", "-version"], check=True)
    pairs = extract_keyframe_pairs(TOS, [205.8, 388.2], tmp_path)  # two close-ups with faces
    assert len(pairs) == 2
    progress: list[float] = []
    res = await caption_keyframes([t for t, _ in pairs], [p for _, p in pairs], llm, model, None,
                                  lambda f, _m: progress.append(f))
    assert progress[-1] == 1.0
    assert len(res.captions) == 2
    for c in res.captions:
        assert CAPTION_RE.match(c.caption), c.caption
        people = int(c.caption.split("people:")[1].split(" ")[0])
        assert people >= 1, c.caption
