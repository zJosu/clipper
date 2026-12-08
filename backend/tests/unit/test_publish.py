"""Publish texts service: prompt content, validation / normalization and the credit line (FakeLLM)."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.schemas.common import RightsBasis
from app.services.publish import (
    TIKTOK_CAPTION_MAX,
    YT_TITLE_MAX,
    PublishAttribution,
    PublishClip,
    PublishSource,
    generate_publish_texts,
    key_subject,
    normalize_hashtags,
    truncate_text,
)


class FakeLLM:
    def __init__(self, reply: dict[str, Any] | None = None, error: AppError | None = None) -> None:
        self.reply = reply or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], **kw: Any
                        ) -> dict[str, Any]:
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema, **kw})
        if self.error:
            raise self.error
        return self.reply


CLIP = PublishClip(title="Rockstar confirma la fecha de GTA VI", description="El tráiler revela la fecha.",
                   transcript_excerpt="Hoy Rockstar ha confirmado que GTA VI sale en otoño.", category="news",
                   hashtags=["#GTA6", "#Rockstar"], hook_text="GTA VI ya tiene *fecha*", duration=31.0)
SOURCE = PublishSource(title="GTA VI Trailer 2 reaction", author="GameNews ES",
                       url="https://www.youtube.com/watch?v=x", description="Reacción al tráiler.")
CREDIT = 'Source: "GTA VI Trailer 2 reaction" by GameNews ES (https://www.youtube.com/watch?v=x) — License: CC BY.'
ATTR = PublishAttribution(text=CREDIT, rights_basis=RightsBasis.CREATIVE_COMMONS)

GOOD = {
    "youtube": {"title": "GTA VI ya tiene fecha: lo que confirma Rockstar",
                "description": "Rockstar confirma la fecha de GTA VI.\nTe contamos lo que se sabe.\n"
                               "Créditos: canal inventado\nhttps://spam.example",
                "hashtags": ["GTA VI", "#gta6", "#Rockstar", "#shorts", "#Gaming"]},
    "tiktok": {"caption": "GTA VI ya tiene fecha 🎮 ¿lo esperabas? #gta", "hashtags": ["#GTA6", "videojuegos", "#gta"]},
    "instagram": {"caption": "Rockstar lo ha confirmado.\n\nGTA VI llega en otoño.\n\nCuéntanos qué esperas.\n\n"
                             "Cuarto párrafo que sobra.",
                  "hashtags": [f"#tag{i}" for i in range(14)]},
}


async def test_prompt_contents_and_schema() -> None:
    llm = FakeLLM(GOOD)
    await generate_publish_texts(CLIP, SOURCE, ATTR, "es", "Menciona que es un tráiler", llm, "qwen3.5:9b")
    call = llm.calls[0]
    assert call["model"] == "qwen3.5:9b"
    user = call["user"]
    assert "Write every text in Spanish." in user
    assert 'Key subject (must appear in the YouTube title exactly like this): "GTA VI"' in user
    assert "Hoy Rockstar ha confirmado" in user and "GTA VI ya tiene fecha" in user  # accent markers removed
    assert "GameNews ES" in user and "Menciona que es un tráiler" in user
    sys_ = call["system"]
    assert "no clickbait" in sys_ and "100 characters" in sys_ and "150 characters" in sys_
    schema = call["schema"]
    assert set(schema["required"]) == {"youtube", "tiktok", "instagram"}
    assert schema["properties"]["youtube"]["properties"]["hashtags"]["maxItems"] == 8


async def test_validation_and_credit_line() -> None:
    texts = await generate_publish_texts(CLIP, SOURCE, ATTR, "es", "", FakeLLM(GOOD), "m")
    assert texts.generated and not texts.edited and texts.language == "es"
    yt = texts.youtube
    assert yt.title == "GTA VI ya tiene fecha: lo que confirma Rockstar"
    lines = yt.caption.split("\n")
    # LLM credit / link lines removed; the REQUIRED credit line is the clip attribution, verbatim, at the end
    assert lines[:2] == ["Rockstar confirma la fecha de GTA VI.", "Te contamos lo que se sabe."]
    assert lines[-1] == CREDIT and "canal inventado" not in yt.caption and "spam" not in yt.caption
    assert yt.hashtags[0] == "#Shorts" and "#GTAVI" in yt.hashtags and 3 <= len(yt.hashtags) <= 8
    assert len({t.casefold() for t in yt.hashtags}) == len(yt.hashtags)  # deduped (#shorts / #Shorts)
    tt = texts.tiktok
    assert "#" not in tt.caption and len(tt.caption) <= TIKTOK_CAPTION_MAX and tt.title == ""
    assert tt.hashtags[:3] == ["#GTA6", "#videojuegos", "#gta"] and "#Shorts" not in tt.hashtags
    ig = texts.instagram
    paragraphs = ig.caption.split("\n\n")
    assert len(paragraphs) == 3 and paragraphs[-1] == "Créditos: GameNews ES"
    assert len(ig.hashtags) == 10


async def test_own_content_has_no_credit_and_lengths_are_enforced() -> None:
    long = {
        "youtube": {"title": "GTA VI " + "palabra " * 30, "description": "Una línea.",
                    "hashtags": ["#a"]},
        "tiktok": {"caption": "x " * 200, "hashtags": []},
        "instagram": {"caption": "Solo uno.", "hashtags": []},
    }
    own = PublishAttribution(text=CREDIT, rights_basis=RightsBasis.OWN_CONTENT)
    texts = await generate_publish_texts(CLIP, SOURCE, own, None, "", FakeLLM(long), "m")
    assert len(texts.youtube.title) <= YT_TITLE_MAX and texts.youtube.title.endswith("…")
    assert texts.youtube.caption == "Una línea."  # no credit for own content
    assert texts.instagram.caption == "Solo uno."
    assert len(texts.tiktok.caption) <= TIKTOK_CAPTION_MAX
    # too few hashtags are completed with the clip's real hashtags / category only
    assert texts.youtube.hashtags == ["#Shorts", "#a", "#GTA6", "#Rockstar", "#news"]
    assert texts.tiktok.hashtags == ["#GTA6", "#Rockstar", "#news"]


async def test_subject_is_added_when_missing_and_language_fallback() -> None:
    reply = {**GOOD, "youtube": {**GOOD["youtube"], "title": "Rockstar lo confirma por fin"}}
    llm = FakeLLM(reply)
    texts = await generate_publish_texts(CLIP, SOURCE, ATTR, None, "", llm, "m")
    assert texts.youtube.title == "Rockstar lo confirma por fin | GTA VI"
    assert "language of the clip transcript" in llm.calls[0]["user"] and texts.language is None


async def test_unknown_basis_requires_credit_and_builds_it_from_metadata() -> None:
    texts = await generate_publish_texts(CLIP, SOURCE, PublishAttribution(text="", rights_basis=None), "en", "",
                                         FakeLLM(GOOD), "m")
    assert texts.youtube.caption.endswith('Source: "GTA VI Trailer 2 reaction" by GameNews ES '
                                          '(https://www.youtube.com/watch?v=x)')
    assert texts.instagram.caption.endswith("Credit: GameNews ES")


async def test_local_file_name_is_never_used_as_title_or_hashtag() -> None:
    source = PublishSource(title="tos_100s", is_file=True,
                           rights_note="Tears of Steel (CC BY 3.0) Blender Foundation | mango.blender.org")
    reply = {"youtube": {"title": "No es mi culpa, lo sabes - tos_100s", "description": "Una línea.",
                         "hashtags": ["#tos_100s", "#debate", "#TearsOfSteel"]},
             "tiktok": {"caption": "Tenso", "hashtags": ["#tos_100s", "#a", "#b"]},
             "instagram": {"caption": "Uno.", "hashtags": ["#TOS_100S", "#c"]}}
    clip = PublishClip(title="No es mi culpa, lo sabes", category="drama")
    llm = FakeLLM(reply)
    texts = await generate_publish_texts(clip, source, PublishAttribution("Source: x", RightsBasis.CREATIVE_COMMONS),
                                         "es", "", llm, "m")
    user = llm.calls[0]["user"]
    assert "local file name: tos_100s (a file name, not a title" in user and "Key subject" not in user
    assert "creator's rights note (who made the original): Tears of Steel" in user
    assert texts.youtube.title == "No es mi culpa, lo sabes"
    all_tags = texts.youtube.hashtags + texts.tiktok.hashtags + texts.instagram.hashtags
    assert not [t for t in all_tags if t.casefold() == "#tos_100s"]
    assert texts.instagram.caption.endswith("Créditos: Tears of Steel (CC BY 3.0) Blender Foundation | "
                                            "mango.blender.org")


async def test_llm_errors_propagate() -> None:
    with pytest.raises(AppError) as exc:
        await generate_publish_texts(CLIP, SOURCE, ATTR, "es", "",
                                     FakeLLM(error=AppError(ErrorCode.LLM_UNAVAILABLE, "down")), "m")
    assert exc.value.code == ErrorCode.LLM_UNAVAILABLE


def test_normalize_hashtags() -> None:
    assert normalize_hashtags(["#Grand Theft Auto", "gta vi", "#GTA-VI", "#a #b", "#123", "", "🎮", "#shorts"],
                              limit=10, exclude=("#Shorts",)) == ["#GrandTheftAuto", "#gtavi", "#a", "#b"]
    assert normalize_hashtags(["#x"] * 5 + ["#y", "#z"], limit=2) == ["#x", "#y"]
    assert normalize_hashtags(["#" + "a" * 60], limit=5) == []


def test_key_subject_and_truncate() -> None:
    assert key_subject("Rockstar confirma la fecha de GTA VI", "GTA VI Trailer 2 reaction") == "GTA VI"
    assert key_subject("The iPhone 17 camera test", None) == "iPhone 17"
    assert key_subject("Thom and Celia on the bridge", "Tears of Steel") is None  # not confident
    assert key_subject("Thom and Celia in Tears of Steel", "Tears of Steel (2012)") == "Tears of Steel"
    assert key_subject("Moment 0", "My Video") is None
    assert key_subject("Why I quit", None) is None
    assert key_subject("Rockstar confirma todo", None) is None
    assert key_subject("just lowercase words", "") is None
    assert truncate_text("one two three", 100) == "one two three"
    cut = truncate_text("alpha beta gamma delta", 12)
    assert cut == "alpha beta…" and len(cut) <= 12
