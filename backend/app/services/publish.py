"""Publish texts per platform (YouTube Shorts, TikTok, Instagram Reels) written by the local LLM.

:func:`generate_publish_texts` asks for a JSON-schema answer and then validates / normalizes it:

* YouTube: title ≤ 100 chars containing the key subject (e.g. "GTA VI") when one is detected; description of 2–4
  short lines + the REQUIRED credit line (the clip's attribution text, verbatim) whenever the rights basis is not
  ``own_content``; 3–8 hashtags including ``#Shorts``.
* TikTok: caption ≤ 150 chars (hashtags kept apart), 3–6 hashtags.
* Instagram: caption of 1–3 short paragraphs (the last one is a short credit when credit is required), ≤ 10
  hashtags.

Hashtags are normalized (``#`` prefix, no spaces / punctuation, deduplicated case-insensitively). Too few valid
hashtags are completed only with real data (the clip's own hashtags, its category); nothing is invented.

The second half of the module is the DB glue shared by the API routes and the ``publish_texts`` job
(:class:`PublishTextsRunner`, registered in the JobManager by ``app.api.publish``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session, col, select

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, not_found
from app.core.proc import CancelToken
from app.db import session_scope
from app.logging_setup import ctx
from app.models.tables import Clip, Project, utcnow
from app.schemas.common import ClipStatus, JobKind, RightsBasis, StageStatus
from app.schemas.composition import PlatformText, PublishTexts, PublishTextsRequest, TextOverlay
from app.services.autoedit import ChatLLM, language_name, strip_emojis

log = logging.getLogger(__name__)

YT_TITLE_MAX = 100
YT_DESC_MAX_LINES = 4
YT_TAGS = (3, 8)
TIKTOK_CAPTION_MAX = 150
TIKTOK_TAGS = (3, 6)
IG_MAX_PARAGRAPHS = 3
IG_TAGS = (0, 10)
HASHTAG_MAX_LEN = 40
EXCERPT_CHARS = 1500
SOURCE_DESC_CHARS = 500
PUBLISH_TEMPERATURE = 0.4

CREDIT_LABELS = {"es": "Créditos", "en": "Credit", "fr": "Crédit", "de": "Quelle", "it": "Crediti",
                 "pt": "Créditos", "ca": "Crèdits", "nl": "Bron"}
_CREDIT_LINE_RE = re.compile(
    r"^\s*(credits?|cr[eé]ditos?|crèdits|cr[eé]dit|source|fuente|font|quelle|bron|fonte|v[ií]deo original|"
    r"original video|license|licencia|attribution|atribuci[oó]n)\b",
    re.IGNORECASE,
)
_HASHTAG_TOKEN_RE = re.compile(r"(?<![\w#])#[^\s#]+", re.UNICODE)
_NON_TAG_CHARS_RE = re.compile(r"[^\w]+", re.UNICODE)
_SPACE_RE = re.compile(r"[ \t]+")


# --------------------------------------------------------------------------- inputs
@dataclass(frozen=True)
class PublishClip:
    title: str
    description: str = ""
    transcript_excerpt: str = ""
    category: str = "general"
    hashtags: list[str] = field(default_factory=list)
    hook_text: str | None = None
    duration: float = 0.0


@dataclass(frozen=True)
class PublishSource:
    title: str | None = None  # for local files this is the file name (``is_file``), not a real title
    author: str | None = None
    url: str | None = None
    description: str | None = None
    is_file: bool = False
    rights_note: str | None = None  # the creator's rights declaration (often names the work and its author)

    @property
    def file_tag(self) -> str | None:
        """Hashtag form of a local file name (never offered as a hashtag)."""
        return normalize_hashtag(self.title or "") if self.is_file else None


@dataclass(frozen=True)
class PublishAttribution:
    text: str = ""
    rights_basis: RightsBasis | None = None

    @property
    def credit_required(self) -> bool:
        return self.rights_basis != RightsBasis.OWN_CONTENT


# --------------------------------------------------------------------------- normalization helpers
def normalize_hashtag(raw: str) -> str | None:
    """``"grand theft auto"`` → ``#grandtheftauto``-style tag (case kept): no spaces / punctuation."""
    body = _NON_TAG_CHARS_RE.sub("", strip_emojis(str(raw or "")).lstrip("#"))
    if not body or body.isdigit() or len(body) > HASHTAG_MAX_LEN:
        return None
    return f"#{body}"


def normalize_hashtags(values: Sequence[str], *, limit: int, exclude: Sequence[str] = ()) -> list[str]:
    """Normalize, split ``"#a #b"`` strings, dedupe case-insensitively, drop ``exclude``, keep ≤ ``limit``."""
    seen = {e.casefold() for e in exclude}
    out: list[str] = []
    for value in values:
        text = str(value or "")
        parts = [p for p in text.split("#") if p.strip()] if text.count("#") > 1 else [text]
        for part in parts:
            tag = normalize_hashtag(part)
            if tag is None or tag.casefold() in seen:
                continue
            seen.add(tag.casefold())
            out.append(tag)
            if len(out) >= limit:
                return out
    return out


def extract_inline_hashtags(text: str) -> tuple[str, list[str]]:
    """Remove ``#tags`` written inside a caption; returns (clean text, tags)."""
    tags = _HASHTAG_TOKEN_RE.findall(text)
    clean = _HASHTAG_TOKEN_RE.sub("", text)
    lines = [_SPACE_RE.sub(" ", ln).strip() for ln in clean.splitlines()]
    return "\n".join(lines).strip(), tags


def truncate_text(text: str, limit: int) -> str:
    """≤ ``limit`` chars, cut at a word boundary with an ellipsis when needed."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    mid_word = not cut[-1:].isspace() and not text[limit - 1].isspace()
    if mid_word and " " in cut.strip():
        cut = cut.rstrip().rsplit(" ", 1)[0]  # do not leave half a word
    cut = cut.rstrip(" ,;:-–—")
    return f"{cut}…"


def _clean_line(text: str) -> str:
    return _SPACE_RE.sub(" ", str(text or "")).strip()


_ROMAN_RE = re.compile(r"^(?:I{1,3}|IV|V|VI{0,3}|IX|X{1,3})$")
_SUBJECT_CONNECTORS = {"of", "the", "de", "del", "la", "el", "and", "y", "&", "da", "do", "di", "von"}


_LEADING_ARTICLES = {"the", "a", "an", "el", "la", "los", "las", "un", "una", "le", "les", "der", "die", "das",
                     "il", "lo", "o", "os", "as"}


def _is_strong(word: str, *, continuing: bool) -> bool:
    """Proper-noun-like token: capitalized, acronym, roman numeral, camel case (iPhone), alphanumeric (GTA6)."""
    if not word:
        return False
    return (
        (word.isupper() and len(word) >= 2 and word.isalpha())
        or (_ROMAN_RE.match(word) is not None and continuing)
        or (any(ch.isdigit() for ch in word) and any(ch.isalpha() for ch in word))
        or (word.isdigit() and continuing)
        or word[:1].isupper()
        or (word[:1].islower() and any(ch.isupper() for ch in word[1:]))
    )


def _subject_spans(text: str) -> list[str]:
    """Spans of proper-noun-like tokens (``Tears of Steel``, ``GTA VI``, ``iPhone 17``).

    A capitalized first word alone is ignored (titles and sentences start with a capital letter)."""
    tokens = [t.strip(".:-") for t in re.findall(r"[\w'’:+.-]+", text or "", flags=re.UNICODE)]
    spans: list[tuple[int, list[str]]] = []
    cur: list[str] = []
    cur_start = 0
    for i, word in enumerate(tokens):
        connector = (bool(cur) and word.casefold() in _SUBJECT_CONNECTORS and i + 1 < len(tokens)
                     and tokens[i + 1][:1].isupper())
        if _is_strong(word, continuing=bool(cur)) or connector:
            if not cur:
                cur_start = i
            cur.append(word)
        else:
            if cur:
                spans.append((cur_start, cur))
            cur = []
    if cur:
        spans.append((cur_start, cur))
    out = []
    for start, sp in spans:
        while sp and sp[-1].casefold() in _SUBJECT_CONNECTORS:
            sp.pop()
        while len(sp) > 1 and sp[0].casefold() in _LEADING_ARTICLES:
            sp.pop(0)
            start += 1
        if not sp:
            continue
        first = sp[0]
        plain_capital = first[:1].isupper() and not first.isupper() and not any(ch.isdigit() for ch in first) \
            and not any(ch.isupper() for ch in first[1:])
        if len(sp) == 1 and start == 0 and plain_capital:
            continue
        out.append(" ".join(sp))
    return out


def _distinctive(span: str) -> bool:
    """Acronym, roman numeral, camel case or alphanumeric token: a name-like subject (``GTA VI``, ``iPhone 17``)."""
    words = span.split()
    return any(
        (w.isupper() and len(w) >= 2 and w.isalpha())
        or (i > 0 and w != "I" and _ROMAN_RE.match(w) is not None)  # "I" is mostly the English pronoun
        or (any(ch.isdigit() for ch in w) and any(ch.isalpha() for ch in w))
        or (w[:1].islower() and any(ch.isupper() for ch in w[1:]))
        for i, w in enumerate(words)
    )


def key_subject(clip_title: str, source_title: str | None) -> str | None:
    """Key subject (proper noun / product / game title) the YouTube title must contain, or ``None``.

    Candidates are spans of capitalized words, acronyms, roman numerals and alphanumerics found in the clip and
    source titles. Only confident ones are returned: present in both titles, or distinctive (``GTA VI``,
    ``iPhone 17``); a plain capitalized phrase seen once (e.g. a file name like "My Video") is not enforced.
    """
    clip_low = (clip_title or "").casefold()
    src_low = (source_title or "").casefold()
    spans = list(dict.fromkeys(_subject_spans(clip_title) + _subject_spans(source_title or "")))

    def score(span: str) -> tuple[int, int, int, int]:
        low = span.casefold()
        both = int(low in src_low and low in clip_low)
        return both, int(_distinctive(span)), int(low in clip_low), len(span.split())

    confident = [sp for sp in spans if 2 <= len(sp) <= 40 and (score(sp)[0] or score(sp)[1])]
    return max(confident, key=score) if confident else None


# --------------------------------------------------------------------------- LLM prompt
PUBLISH_SYSTEM = """\
You write the texts used to publish a short vertical video clip on YouTube Shorts, TikTok and Instagram Reels.
Rules:
- honest: describe only what the clip really shows or says; no clickbait lies, no invented facts, numbers or \
outcomes; no fake urgency;
- YouTube title: max 100 characters, specific, includes the key subject (names, game, product, event) exactly as \
written; no hashtags in the title;
- YouTube description: 2 to 4 short lines about the clip (no links, no credits: the app adds the credit line);
- YouTube hashtags: 3 to 8, relevant, including #Shorts;
- TikTok caption: max 150 characters, conversational, no hashtags inside the caption; TikTok hashtags: 3 to 6;
- Instagram caption: 1 to 3 short paragraphs, no hashtags inside the caption, no credits; Instagram hashtags: \
up to 10;
- hashtags are single words without spaces (CamelCase allowed), specific to the topic, not spam;
- you may use at most one or two emojis in the TikTok / Instagram captions, none in the YouTube title.
Answer with JSON only."""


def publish_schema() -> dict[str, Any]:
    tags = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "properties": {
            "youtube": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "description": {"type": "string"},
                               "hashtags": {**tags, "minItems": 3, "maxItems": 8}},
                "required": ["title", "description", "hashtags"],
            },
            "tiktok": {
                "type": "object",
                "properties": {"caption": {"type": "string"}, "hashtags": {**tags, "minItems": 3, "maxItems": 6}},
                "required": ["caption", "hashtags"],
            },
            "instagram": {
                "type": "object",
                "properties": {"caption": {"type": "string"}, "hashtags": {**tags, "maxItems": 10}},
                "required": ["caption", "hashtags"],
            },
        },
        "required": ["youtube", "tiktok", "instagram"],
    }


def build_publish_prompt(
    clip: PublishClip,
    source: PublishSource,
    language: str | None,
    extra_instructions: str,
    subject: str | None,
) -> str:
    lang = language_name(language)
    lines = [f"Write every text in {lang}." if lang else
             "Write every text in the language of the clip transcript (or of its title)."]
    if subject:
        lines.append(f'Key subject (must appear in the YouTube title exactly like this): "{subject}"')
    lines.append("")
    lines.append("CLIP")
    lines.append(f"title: {_clean_line(clip.title)}")
    if clip.hook_text:
        lines.append(f"on-screen hook: {_clean_line(clip.hook_text.replace('*', ''))}")
    if clip.description:
        lines.append(f"summary: {_clean_line(clip.description)}")
    lines.append(f"category: {clip.category or 'general'}")
    if clip.duration > 0:
        lines.append(f"duration: {clip.duration:.0f} s")
    if clip.hashtags:
        lines.append(f"suggested hashtags: {' '.join(clip.hashtags[:10])}")
    excerpt = " ".join((clip.transcript_excerpt or "").split())
    if len(excerpt) > EXCERPT_CHARS:
        excerpt = excerpt[:EXCERPT_CHARS].rsplit(" ", 1)[0] + " …"
    lines.append(f"transcript: {excerpt or '(no speech in this clip)'}")
    lines.append("")
    lines.append("ORIGINAL VIDEO (context only)")
    if source.title and source.is_file:
        lines.append(f"local file name: {_clean_line(source.title)} (a file name, not a title: never copy it into "
                     "the texts or the hashtags)")
    elif source.title:
        lines.append(f"title: {_clean_line(source.title)}")
    if source.rights_note:
        lines.append(f"creator's rights note (who made the original): {_clean_line(source.rights_note)}")
    if source.author:
        lines.append(f"channel / author: {_clean_line(source.author)}")
    if source.description:
        desc = " ".join(source.description.split())
        if len(desc) > SOURCE_DESC_CHARS:
            desc = desc[:SOURCE_DESC_CHARS].rsplit(" ", 1)[0] + " …"
        lines.append(f"description: {desc}")
    extra = " ".join((extra_instructions or "").split())
    if extra:
        lines.append("")
        lines.append("Extra instructions from the creator (follow them unless they conflict with the honesty "
                     f"rules): {extra}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- validation
def credit_text(attribution: PublishAttribution, source: PublishSource) -> str:
    """The credit line: the clip attribution (verbatim) or, if empty, one built from the source metadata."""
    text = " ".join((attribution.text or "").split())
    if text:
        return text
    parts = []
    if source.title:
        parts.append(f'"{source.title.strip()}"')
    if source.author:
        parts.append(f"by {source.author.strip()}")
    if source.url:
        parts.append(f"({source.url.strip()})")
    return ("Source: " + " ".join(parts)) if parts else ""


def short_credit(source: PublishSource, language: str | None) -> str:
    base = (language or "en").lower().split("-")[0]
    label = CREDIT_LABELS.get(base, "Credit")
    note = " ".join((source.rights_note or "").split())
    who = source.author or (note[:120] if source.is_file and note else None) or (
        None if source.is_file else source.title)
    return f"{label}: {who.strip()}" if who else ""


def _fill_tags(tags: list[str], clip: PublishClip, *, minimum: int, limit: int, exclude: Sequence[str] = ()
               ) -> list[str]:
    if len(tags) >= minimum:
        return tags[:limit]
    extra = list(clip.hashtags)
    if clip.category and clip.category not in ("general", "other"):
        extra.append(clip.category)
    return normalize_hashtags([*tags, *extra], limit=limit, exclude=exclude)


def validate_publish_texts(
    raw: dict[str, Any],
    *,
    clip: PublishClip,
    source: PublishSource,
    attribution: PublishAttribution,
    language: str | None,
    subject: str | None,
) -> PublishTexts:
    yt = raw.get("youtube") if isinstance(raw.get("youtube"), dict) else {}
    tt = raw.get("tiktok") if isinstance(raw.get("tiktok"), dict) else {}
    ig = raw.get("instagram") if isinstance(raw.get("instagram"), dict) else {}
    assert isinstance(yt, dict) and isinstance(tt, dict) and isinstance(ig, dict)

    # ---- YouTube
    title_raw, title_tags = extract_inline_hashtags(strip_emojis(" ".join(str(yt.get("title") or "").split())))
    title = title_raw.strip().strip("\"'“”«»").strip()
    if source.is_file and source.title and source.title.casefold() in title.casefold():
        title = re.sub(re.escape(source.title), "", title, flags=re.IGNORECASE)
        title = re.sub(r"\s*[-–—|:]\s*$|^\s*[-–—|:]\s*", "", " ".join(title.split())).strip()
    title = title or _clean_line(clip.title)
    if subject and subject.casefold() not in title.casefold() and len(title) + len(subject) + 3 <= YT_TITLE_MAX:
        title = f"{title} | {subject}"
    title = truncate_text(title, YT_TITLE_MAX)

    desc_text, desc_tags = extract_inline_hashtags(str(yt.get("description") or ""))
    desc_lines = [_clean_line(ln) for ln in desc_text.splitlines()]
    desc_lines = [ln for ln in desc_lines if ln and not _CREDIT_LINE_RE.match(ln) and "http" not in ln.lower()]
    desc_lines = desc_lines[:YT_DESC_MAX_LINES]
    if not desc_lines and clip.description:
        desc_lines = [_clean_line(clip.description)]
    credit = credit_text(attribution, source) if attribution.credit_required else ""
    description = "\n".join(desc_lines)
    if credit:
        description = f"{description}\n\n{credit}" if description else credit

    no_tags = (source.file_tag,) if source.file_tag else ()
    yt_tags = normalize_hashtags(["#Shorts", *(yt.get("hashtags") or []), *title_tags, *desc_tags],
                                 limit=YT_TAGS[1], exclude=no_tags)
    yt_tags = _fill_tags(yt_tags, clip, minimum=YT_TAGS[0], limit=YT_TAGS[1], exclude=no_tags)

    # ---- TikTok
    tt_caption, tt_inline = extract_inline_hashtags(str(tt.get("caption") or ""))
    tt_caption = truncate_text(" ".join(tt_caption.split()), TIKTOK_CAPTION_MAX)
    tt_tags = normalize_hashtags([*(tt.get("hashtags") or []), *tt_inline], limit=TIKTOK_TAGS[1],
                                 exclude=("#shorts", *no_tags))
    tt_tags = _fill_tags(tt_tags, clip, minimum=TIKTOK_TAGS[0], limit=TIKTOK_TAGS[1],
                         exclude=("#shorts", *no_tags))

    # ---- Instagram
    ig_caption, ig_inline = extract_inline_hashtags(str(ig.get("caption") or ""))
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", ig_caption) if p.strip()]
    if len(paragraphs) == 1 and "\n" in ig_caption.strip():
        paragraphs = [_clean_line(ln) for ln in ig_caption.splitlines() if ln.strip()]
    paragraphs = [p for p in paragraphs if not _CREDIT_LINE_RE.match(p)]
    ig_credit = short_credit(source, language) if attribution.credit_required else ""
    keep = IG_MAX_PARAGRAPHS - (1 if ig_credit else 0)
    paragraphs = paragraphs[:keep]
    if ig_credit:
        paragraphs.append(ig_credit)
    ig_tags = normalize_hashtags([*(ig.get("hashtags") or []), *ig_inline], limit=IG_TAGS[1],
                                 exclude=("#shorts", *no_tags))

    return PublishTexts(
        language=language,
        youtube=PlatformText(title=title, caption=description, hashtags=yt_tags),
        tiktok=PlatformText(title="", caption=tt_caption, hashtags=tt_tags),
        instagram=PlatformText(title="", caption="\n\n".join(paragraphs), hashtags=ig_tags),
        generated=True,
        edited=False,
    )


async def generate_publish_texts(
    clip: PublishClip,
    source: PublishSource,
    attribution: PublishAttribution,
    language: str | None,
    extra_instructions: str,
    llm: ChatLLM,
    model: str,
    token: CancelToken | None = None,
) -> PublishTexts:
    """One structured LLM request → validated ``PublishTexts`` (``generated=True``). LLM errors propagate."""
    subject = key_subject(clip.title, None if source.is_file else source.title)
    user = build_publish_prompt(clip, source, language, extra_instructions, subject)
    raw = await llm.chat_json(model, PUBLISH_SYSTEM, user, publish_schema(), temperature=PUBLISH_TEMPERATURE,
                              token=token)
    return validate_publish_texts(raw, clip=clip, source=source, attribution=attribution, language=language,
                                  subject=subject)


# =========================================================================== DB glue (API + job)
def _clips_svc() -> Any:
    from app.services import clips as clips_service

    return clips_service


def publish_language(project: Project, requested: str | None, transcript_language: str | None = None) -> str | None:
    """Requested language → project subtitle language → transcript language (``None`` = clip language)."""
    if requested and requested.strip():
        return requested.strip()
    settings = _clips_svc().project_settings(project)
    return settings.subtitle_language or project.transcript_language or transcript_language


def publish_inputs(clip: Clip, project: Project) -> tuple[PublishClip, PublishSource, PublishAttribution]:
    meta = project.source_metadata or {}
    confirmation = project.rights_confirmation or {}
    basis_raw = confirmation.get("basis")
    try:
        basis = RightsBasis(basis_raw) if basis_raw else None
    except ValueError:
        basis = None
    hook = None
    for raw in clip.overlays or []:
        try:
            ov = TextOverlay.model_validate(raw)
        except ValueError:
            continue
        if ov.kind == "hook":
            hook = ov.text
            break
    attribution_text = clip.attribution_text or str((project.attribution or {}).get("text") or "")
    return (
        PublishClip(
            title=clip.title,
            description=clip.description,
            transcript_excerpt=clip.transcript_excerpt,
            category=clip.category,
            hashtags=list(clip.hashtags or []),
            hook_text=hook,
            duration=max(0.0, clip.end - clip.start),
        ),
        PublishSource(
            title=str(meta.get("title") or project.title or "") or None,
            author=project.author or (str(meta.get("author")) if meta.get("author") else None),
            url=project.source_url,
            description=str(meta.get("description") or "") or None,
            is_file=project.source_type == "local",
            rights_note=str(confirmation.get("note") or "") or None,
        ),
        PublishAttribution(text=attribution_text, rights_basis=basis),
    )


@asynccontextmanager
async def hold_ml_lock(lock: asyncio.Semaphore, timeout: float | None = None) -> AsyncIterator[None]:
    """Hold the JobManager's ``ml_lock``; with ``timeout`` raise 409 ``conflict`` (recoverable) when it is not
    free in time (a long transcription / analysis holds it), instead of waiting forever."""
    if timeout is None:
        await lock.acquire()
    else:
        try:
            await asyncio.wait_for(lock.acquire(), timeout=timeout)
        except TimeoutError as exc:
            raise AppError(ErrorCode.CONFLICT, "The local AI is busy with another job (transcription or "
                           "analysis). Try again when it finishes.", recoverable=True) from exc
    try:
        yield
    finally:
        lock.release()


def make_llm() -> Any:
    settings = get_settings()
    return _clips_svc().svc("llm").LLMClient(settings.ollama_url, settings.llm_timeout_s)


async def generate_for_clip(
    clip_id: str,
    request: PublishTextsRequest,
    *,
    llm: Any,
    model: str,
    ml_lock: asyncio.Semaphore,
    token: CancelToken | None = None,
    skip_edited: bool = False,
    lock_timeout: float | None = None,
) -> PublishTexts | None:
    """Generate and persist ``clip.publish`` (holding ``ml_lock`` only during the LLM call).

    With ``skip_edited`` a clip whose texts were edited by the user is left untouched (returns ``None``).
    """
    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        if clip is None:
            raise not_found("Clip", clip_id)
        project = s.get(Project, clip.project_id)
        if project is None:
            raise not_found("Project", clip.project_id)
        if skip_edited and (clip.publish or {}).get("edited"):
            return None
        inputs = publish_inputs(clip, project)
        language = publish_language(project, request.language)
    async with hold_ml_lock(ml_lock, lock_timeout):
        texts = await generate_publish_texts(*inputs, language, request.extra_instructions, llm, model, token)
    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        if clip is None:
            raise not_found("Clip", clip_id)
        clip.publish = texts.model_dump(mode="json")
        clip.updated_at = utcnow()
        s.add(clip)
        s.commit()
        s.refresh(clip)
        _clips_svc().publish_clip(clip, s.get(Project, clip.project_id))
    log.info("publish texts generated", extra=ctx(clip_id=clip_id, language=language))
    return texts


def project_clip_ids(session: Session, project_id: str) -> list[str]:
    """Clips of a project eligible for publish texts (all but rejected), in rank order."""
    rows = session.exec(
        select(Clip).where(Clip.project_id == project_id)
        .where(col(Clip.status) != ClipStatus.REJECTED.value)
        .order_by(col(Clip.rank), col(Clip.start))
    ).all()
    return [c.id for c in rows]


def _stage_key(clip_id: str) -> str:
    return f"publish:{clip_id}"


class PublishTextsRunner:
    """``JobRunner`` of ``JobKind.PUBLISH_TEXTS`` (payload: ``clip_ids``, ``language``, ``extra_instructions``).

    One stage per clip; progress is the real number of clips done. Clips whose texts were edited by the user are
    skipped. A failing clip does not stop the others; the job fails at the end if any clip failed (like EXPORT).
    """

    def plan_stages(self, kind: JobKind, payload: dict[str, Any]) -> list[tuple[str, str]]:
        ids = list(payload.get("clip_ids") or [])
        return [(_stage_key(cid), f"Writing publish texts {i + 1}/{len(ids)}") for i, cid in enumerate(ids)]

    async def run(self, handle: Any) -> dict[str, Any]:
        clip_ids = [str(c) for c in handle.payload.get("clip_ids") or []]
        if not clip_ids:
            raise AppError(ErrorCode.VALIDATION, "Publish texts job without clips")
        request = PublishTextsRequest(language=handle.payload.get("language"),
                                      extra_instructions=str(handle.payload.get("extra_instructions") or ""))
        handle.set_stages(self.plan_stages(JobKind.PUBLISH_TEXTS, {"clip_ids": clip_ids}))
        with session_scope() as s:
            model = _clips_svc().effective_config(s).llm_model
        llm = make_llm()
        await llm.ensure_model(model, token=handle.token)
        done: list[str] = []
        skipped: list[str] = []
        failed: list[dict[str, Any]] = []
        for clip_id in clip_ids:
            handle.token.raise_if_cancelled()
            key = _stage_key(clip_id)
            handle.start_stage(key, "Waiting for the local AI" if handle.ml_lock.locked() else "")
            try:
                texts = await generate_for_clip(clip_id, request, llm=llm, model=model, ml_lock=handle.ml_lock,
                                                token=handle.token, skip_edited=True)
            except AppError as exc:
                if handle.token.cancelled or exc.code == ErrorCode.CANCELLED:
                    handle.finish_stage(key, StageStatus.CANCELLED, "Cancelled")
                    raise
                handle.finish_stage(key, StageStatus.FAILED, exc.message, error=exc)
                failed.append({"clip_id": clip_id, "error": exc.to_dict()})
                if exc.code in (ErrorCode.LLM_UNAVAILABLE, ErrorCode.MODEL_NOT_INSTALLED):
                    break  # the LLM is gone: the remaining clips would fail the same way
                continue
            except asyncio.CancelledError:
                handle.finish_stage(key, StageStatus.CANCELLED, "Cancelled")
                raise
            if texts is None:
                skipped.append(clip_id)
                handle.finish_stage(key, StageStatus.SKIPPED, "Edited by the user: kept")
            else:
                done.append(clip_id)
                handle.finish_stage(key, StageStatus.DONE)
            handle.set_result({"clip_ids": done, "skipped": skipped, "failed": failed})
        result = {"clip_ids": done, "skipped": skipped, "failed": failed}
        if failed:
            first = failed[0]["error"]
            code = ErrorCode(first["code"]) if first["code"] in ErrorCode._value2member_map_ else ErrorCode.INTERNAL
            raise AppError(code, f"{len(failed)} of {len(clip_ids)} clips failed: {first['message']}",
                           recoverable=True, details=result)
        return result
