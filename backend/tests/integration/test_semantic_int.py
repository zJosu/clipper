"""Slow test: real Ollama (qwen3.5:9b) on a handcrafted ~3 min video-game transcript.

Run with: ``uv run pytest -m slow tests/integration/test_semantic_int.py -s``
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.core.errors import AppError
from app.schemas.common import ClipOrigin
from app.schemas.settings import GenerationSettings
from app.services.llm import LLMClient
from app.services.selection import select_clips
from app.services.semantic import analyze_content
from tests.ai_fixtures import make_transcript

pytestmark = pytest.mark.slow

SENTENCES = [
    "Hey everyone and welcome back to the channel, remember to subscribe and hit the bell so you never miss a video.",
    "Today we have a lot to cover about Starfall Odyssey, so grab a coffee and let's get started right away.",
    "First, the big one: the studio officially confirmed this morning that Starfall Odyssey 2 launches on March 14th.",
    "The date was published on the official blog and the game director repeated it during the developer livestream.",
    "It will be released on PC, PlayStation 5 and Xbox Series, and preorders open next Friday at 59 dollars.",
    "This video is sponsored by NordShield VPN, use my code in the description to get three extra months for free.",
    "Seriously, it helps the channel a lot, so please check the link below and support the sponsor.",
    "Now a rumour: some people on Reddit believe there is a secret level on Mars, but nothing has been confirmed.",
    "Honestly I think it is just a fan theory based on one blurry screenshot from a trailer that leaked last month.",
    "Second confirmed piece of news: the developers announced that free update 1.5 for the first game arrives next Tuesday.",
    "The official patch notes confirm a new photo mode, two extra difficulty levels and support for 120 frames per second.",
    "They also confirmed that save files from the first game will carry over to the sequel with all your unlocked ships.",
    "Did you know that the main theme was recorded with a real orchestra in Prague in only two days?",
    "The composer said in an interview that they used old radio static to create the sounds of the alien creatures.",
    "Personally, I think the deluxe edition is way too expensive, and many fans are angry about what it includes.",
    "It costs 99 dollars and adds a cosmetic pack that a lot of players are already calling a cash grab.",
    "There is also speculation that the sequel will have co-op, but the studio refused to comment on that question.",
    "Third and last confirmed news: the studio confirmed a free demo will be available on all platforms on February 20th.",
    "The demo includes the first two missions and your progress will transfer to the full game at launch.",
    "That's all for today, thanks for watching, leave a comment with your opinion and see you in the next video.",
]
NEWS_SENTENCES = {2, 3, 4, 9, 10, 11, 17, 18}
SPONSOR_SENTENCES = {5, 6}


def _ollama_ready(model: str) -> bool:
    try:
        r = httpx.get(f"{get_settings().ollama_url}/api/tags", timeout=3)
        names = [m.get("name") for m in r.json().get("models", [])]
    except (httpx.HTTPError, ValueError):
        return False
    return model in names


class TimedLLM(LLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.latencies: list[float] = []

    async def chat_json(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            return await super().chat_json(*args, **kwargs)
        finally:
            self.latencies.append(time.monotonic() - t0)


async def test_real_llm_confirmed_news_only() -> None:
    model = get_settings().llm_model
    if not _ollama_ready(model):
        pytest.skip(f"Ollama with {model} is not available")
    tr = make_transcript(SENTENCES)
    duration = tr.duration
    settings = GenerationSettings(min_duration=12, max_duration=45, min_score=30)
    llm = TimedLLM()
    instructions = "Find only confirmed news"
    try:
        res = await analyze_content(
            transcript=tr, scenes=None, visual=None, audio=None, vision=None, duration=duration,
            instructions=instructions, settings=settings, llm=llm, model=model,
        )
    except AppError as exc:  # pragma: no cover - surfaced for diagnosis
        pytest.fail(f"{exc.code}: {exc.message}")

    print(f"\nduration={duration:.1f}s windows={len(llm.latencies)} latency/window="
          f"{[round(x, 1) for x in llm.latencies]}s")
    ai = [c for c in res.candidates if c.origin == ClipOrigin.AI]
    for c in ai:
        print(f"  [{c.start:6.1f}-{c.end:6.1f}] {c.category:<12} match={c.instruction_match} "
              f"int={c.interest} {c.title}")
    assert res.selection_mode == "ai"
    assert ai, "the LLM returned no valid moments"
    seg_bounds = {s.start for s in tr.segments}, {s.end for s in tr.segments}
    for c in ai:
        assert 0 <= c.start < c.end <= duration
        assert c.start in seg_bounds[0] and c.end in seg_bounds[1]  # mapped from ids, not free timestamps
        assert len(c.title) <= 70 and c.instruction_match is not None
        assert c.segment_ids

    clips = select_clips(res, transcript=tr, scenes=None, visual=None, audio=None, duration=duration,
                         settings=settings, instructions=instructions)
    for p in clips:
        print(f"  #{p.rank} [{p.start:6.1f}-{p.end:6.1f}] overall={p.scores.overall} {p.title} {p.hashtags}")
    assert clips
    for p in clips:
        ids = {s.id for s in tr.segments if s.end > p.start and s.start < p.end}
        assert ids & NEWS_SENTENCES, f"selected clip without confirmed news: {p.title}"
        assert not ids <= SPONSOR_SENTENCES
