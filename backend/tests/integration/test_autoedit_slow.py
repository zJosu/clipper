"""Real local LLM (Ollama ``qwen3.5:9b``): hooks and publish texts in Spanish and English.

Run with ``uv run pytest -m slow tests/integration/test_autoedit_slow.py -s`` (prints the measured latencies).
"""

from __future__ import annotations

import re
import time

import pytest

from app.config import get_settings
from app.schemas.common import RightsBasis
from app.services.autoedit import HookInput, count_words, generate_hooks, suggest_hook
from app.services.llm import LLMClient
from app.services.publish import (
    TIKTOK_CAPTION_MAX,
    YT_TITLE_MAX,
    PublishAttribution,
    PublishClip,
    PublishSource,
    generate_publish_texts,
)

pytestmark = pytest.mark.slow

ES_WORDS = re.compile(r"\b(el|la|los|las|de|que|y|en|un|una|por|con|para|es|ya|su|lo|del|al)\b", re.IGNORECASE)
EN_WORDS = re.compile(r"\b(the|a|an|of|and|to|in|is|for|with|this|that|you|it|on|your|how)\b", re.IGNORECASE)

ES_CLIPS = [
    HookInput("es1", "Rockstar confirma la fecha de lanzamiento de GTA VI",
              "Hoy Rockstar ha confirmado por fin que GTA VI saldrá el 26 de mayo. Después de dos retrasos, "
              "la compañía asegura que esta vez la fecha es definitiva y que habrá un nuevo tráiler en marzo.",
              "Rockstar ha confirmado por fin que GTA VI saldrá el 26 de mayo.", "news"),
    HookInput("es2", "El mapa de Vice City es dos veces más grande",
              "Según los datos filtrados, el mapa de Vice City duplica el tamaño del de GTA V, con más interiores "
              "y zonas de pantano que se pueden explorar en barca.", None, "curiosities"),
    HookInput("es3", "Cuánto costará GTA VI",
              "Muchos temían un precio de cien euros, pero la tienda confirmó que costará 79,99 en la edición "
              "estándar.", "Muchos temían un precio de cien euros.", "news"),
]
EN_CLIPS = [
    HookInput("en1", "Thom and Celia argue on the bridge",
              "You never cared about me. I'm going to Amsterdam. Thom, wait! It was just a robot, Celia.",
              "You never cared about me.", "drama"),
    HookInput("en2", "The robots attack the old church",
              "Fire! They're coming through the roof. Hold the line, we only have one shot at this.", None, "action"),
]


@pytest.fixture(scope="module")
def llm() -> LLMClient:
    return LLMClient(get_settings().ollama_url, 600)


MODEL = "qwen3.5:9b"


async def test_hooks_spanish_and_english(llm: LLMClient) -> None:
    await llm.ensure_model(MODEL)
    await llm.preload(MODEL)
    for lang, clips, pattern in (("es", ES_CLIPS, ES_WORDS), ("en", EN_CLIPS, EN_WORDS)):
        t0 = time.monotonic()
        hooks = await generate_hooks(clips, lang, llm, MODEL, fallback_on_error=False)
        elapsed = time.monotonic() - t0
        print(f"\n[hooks {lang}] {len(clips)} clips in {elapsed:.1f} s: {hooks}")
        assert set(hooks) == {c.clip_id for c in clips}
        for clip in clips:
            text = hooks[clip.clip_id]
            assert text and count_words(text) <= 8 and "#" not in text
            assert text.count("*") in (0, 2)
        joined = " ".join(hooks.values())
        assert pattern.search(joined) or lang == "en", joined

    t0 = time.monotonic()
    s = await suggest_hook(ES_CLIPS[0], "es", llm, MODEL)
    print(f"\n[suggest_hook es] {time.monotonic() - t0:.1f} s: {s}")
    assert s.text and count_words(s.text) <= 8 and len(s.alternatives) >= 2


@pytest.mark.parametrize("lang", ["es", "en"])
async def test_publish_texts_real(llm: LLMClient, lang: str) -> None:
    await llm.ensure_model(MODEL)
    clip = PublishClip(
        title="Rockstar confirma la fecha de GTA VI" if lang == "es" else "Rockstar confirms the GTA VI date",
        description="Rockstar anuncia la fecha definitiva tras dos retrasos." if lang == "es"
        else "Rockstar announces the final date after two delays.",
        transcript_excerpt=ES_CLIPS[0].transcript_excerpt, category="news", hashtags=["#GTA6"],
        hook_text="GTA VI ya tiene *fecha*", duration=34)
    source = PublishSource(title="GTA VI: todo lo que sabemos", author="Noticias Gaming",
                           url="https://www.youtube.com/watch?v=example", description="Resumen de noticias.")
    credit = ('Source: "GTA VI: todo lo que sabemos" by Noticias Gaming (https://www.youtube.com/watch?v=example) '
              "— License: Creative Commons Attribution license (reuse allowed).")
    t0 = time.monotonic()
    texts = await generate_publish_texts(clip, source, PublishAttribution(credit, RightsBasis.CREATIVE_COMMONS),
                                         lang, "", llm, MODEL)
    elapsed = time.monotonic() - t0
    print(f"\n[publish {lang}] {elapsed:.1f} s\n{texts.model_dump_json(indent=2)}")
    yt = texts.youtube
    assert 0 < len(yt.title) <= YT_TITLE_MAX and "gta vi" in yt.title.casefold()
    assert yt.caption.endswith(credit) and 1 <= len(yt.caption.split("\n\n")[0].split("\n")) <= 4
    assert "#Shorts" in yt.hashtags and 3 <= len(yt.hashtags) <= 8
    assert 0 < len(texts.tiktok.caption) <= TIKTOK_CAPTION_MAX and 3 <= len(texts.tiktok.hashtags) <= 6
    assert texts.instagram.caption and len(texts.instagram.hashtags) <= 10
    assert texts.instagram.caption.split("\n\n")[-1].endswith("Noticias Gaming")
    body = f"{yt.title} {texts.tiktok.caption} {texts.instagram.caption}"
    assert (ES_WORDS if lang == "es" else EN_WORDS).search(body)
    for tag in yt.hashtags + texts.tiktok.hashtags + texts.instagram.hashtags:
        assert re.fullmatch(r"#\w+", tag), tag
