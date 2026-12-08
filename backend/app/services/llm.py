"""Async client for a local Ollama server (``/api/tags``, ``/api/chat``).

* ``chat_json`` asks for structured output with ``format`` = JSON Schema (constrained decoding), always sends
  ``"think": false`` (qwen3.x are "thinking" models; we want the answer only), validates the required top-level
  keys and retries once at temperature 0 when the reply is not valid JSON.
* Every request runs as an ``asyncio`` task while the caller polls the ``CancelToken`` every 0.25 s, so a user
  cancellation aborts the HTTP request promptly (Ollama stops generating when the connection is closed).
* Connection problems map to ``LLM_UNAVAILABLE`` and missing models to ``MODEL_NOT_INSTALLED``; both are
  recoverable so the UI can offer *Retry* or *Continue without LLM*.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import time
from collections.abc import Awaitable
from typing import Any, TypeVar

import httpx

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.logging_setup import ctx

log = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_NUM_CTX = 16384
CANCEL_POLL_S = 0.25

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def _strip_reasoning(text: str) -> str:
    """Remove ``<think>`` blocks and Markdown code fences some models emit despite instructions."""
    text = _THINK_RE.sub("", text).strip()
    m = _FENCE_RE.match(text)
    return m.group(1).strip() if m else text


def _model_matches(wanted: str, available: str) -> bool:
    """``qwen3.5:9b`` matches ``qwen3.5:9b``; an untagged name matches ``:latest``."""
    w = wanted if ":" in wanted else f"{wanted}:latest"
    a = available if ":" in available else f"{available}:latest"
    return w == a


class LLMClient:
    """Thin, cancellable Ollama client. Creates a short-lived ``httpx.AsyncClient`` per request so the object
    is safe to share across event loops (pipeline worker, API handlers, tests)."""

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        *,
        num_ctx: int = DEFAULT_NUM_CTX,
        transport: httpx.AsyncBaseTransport | None = None,
        keep_alive: str | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.ollama_url).rstrip("/")
        self.timeout = float(timeout if timeout is not None else settings.llm_timeout_s)
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive if keep_alive is not None else settings.llm_keep_alive
        self._transport = transport  # injectable for tests (httpx.MockTransport)

    # ------------------------------------------------------------------ plumbing
    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        t = self.timeout if timeout is None else timeout
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(t, connect=min(5.0, t)),
            transport=self._transport,
        )

    @staticmethod
    async def _cancellable(aw: Awaitable[T], token: CancelToken | None) -> T:
        """Await ``aw`` as a task, polling ``token`` every 0.25 s; cancel the task when the token fires."""
        task: asyncio.Task[T] = asyncio.ensure_future(aw)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=CANCEL_POLL_S)
                if done:
                    return task.result()
                if token is not None and token.cancelled:
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task
                    raise CancelledError()
        except asyncio.CancelledError:
            task.cancel()
            raise

    def _unavailable(self, exc: Exception) -> AppError:
        if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
            msg = f"The local LLM (Ollama) did not answer within {self.timeout:.0f} s."
        else:
            msg = (
                f"Cannot reach Ollama at {self.base_url}. Make sure it is running "
                "(`ollama serve` or the Ollama app) and retry, or continue without the LLM."
            )
        return AppError(
            ErrorCode.LLM_UNAVAILABLE,
            msg,
            recoverable=True,
            details={"base_url": self.base_url, "error": type(exc).__name__},
        )

    async def _post_chat(self, payload: dict[str, Any], token: CancelToken | None) -> dict[str, Any]:
        model = str(payload.get("model"))

        async def _do() -> httpx.Response:
            async with self._client() as client:
                return await client.post("/api/chat", json=payload)

        if token is not None:
            token.raise_if_cancelled()
        try:
            resp = await self._cancellable(_do(), token)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise self._unavailable(exc) from exc

        if resp.status_code == 404:
            raise self._not_installed(model)
        if resp.status_code >= 400:
            try:
                err = str(resp.json().get("error", ""))
            except (ValueError, AttributeError):
                err = resp.text[:500]
            if "not found" in err.lower() and "model" in err.lower():
                raise self._not_installed(model)
            raise AppError(
                ErrorCode.LLM_BAD_RESPONSE,
                f"Ollama returned HTTP {resp.status_code}: {err or 'unknown error'}",
                recoverable=True,
                details={"status": resp.status_code, "model": model},
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise AppError(
                ErrorCode.LLM_BAD_RESPONSE, "Ollama returned a non-JSON HTTP body", recoverable=True
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
            raise AppError(
                ErrorCode.LLM_BAD_RESPONSE, "Ollama reply has no 'message' object", recoverable=True
            )
        return data

    @staticmethod
    def _not_installed(model: str) -> AppError:
        return AppError(
            ErrorCode.MODEL_NOT_INSTALLED,
            f"The model '{model}' is not installed in Ollama. Run `ollama pull {model}` and retry, "
            "or continue without the LLM.",
            recoverable=True,
            details={"model": model, "command": f"ollama pull {model}"},
        )

    def _payload(
        self,
        model: str,
        system: str,
        user: str,
        temperature: float,
        images: list[bytes] | None,
        schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        user_msg: dict[str, Any] = {"role": "user", "content": user}
        if images:
            user_msg["images"] = [base64.b64encode(b).decode("ascii") for b in images]
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, user_msg],
            "stream": False,
            "think": False,
            "options": {"temperature": temperature, "num_ctx": self.num_ctx},
        }
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive
        if schema is not None:
            payload["format"] = schema
        return payload

    # ------------------------------------------------------------------ public API
    async def list_models(self, token: CancelToken | None = None) -> list[str]:
        """Names of locally installed models. ``LLM_UNAVAILABLE`` (recoverable) if Ollama does not respond."""

        async def _do() -> httpx.Response:
            async with self._client(timeout=min(self.timeout, 10.0)) as client:
                return await client.get("/api/tags")

        try:
            resp = await self._cancellable(_do(), token)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise self._unavailable(exc) from exc
        if resp.status_code >= 400:
            raise AppError(
                ErrorCode.LLM_UNAVAILABLE,
                f"Ollama /api/tags returned HTTP {resp.status_code}",
                recoverable=True,
                details={"base_url": self.base_url},
            )
        try:
            models = resp.json().get("models", [])
        except (ValueError, AttributeError) as exc:
            raise AppError(
                ErrorCode.LLM_UNAVAILABLE, "Unexpected reply from Ollama /api/tags", recoverable=True
            ) from exc
        names: list[str] = []
        for m in models if isinstance(models, list) else []:
            if isinstance(m, dict):
                name = m.get("name") or m.get("model")
                if isinstance(name, str):
                    names.append(name)
        return names

    async def preload(self, model: str, token: CancelToken | None = None) -> float:
        """Load ``model`` into memory (same ``num_ctx`` as the chat calls, so Ollama does not reload it later).

        Returns Ollama's load time in seconds (≈ 0 when the model was already resident). Errors propagate like
        any other request (``LLM_UNAVAILABLE`` / ``MODEL_NOT_INSTALLED``).
        """
        payload: dict[str, Any] = {"model": model, "prompt": "", "stream": False, "think": False,
                                   "options": {"num_ctx": self.num_ctx}}
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive

        async def _do() -> httpx.Response:
            async with self._client() as client:
                return await client.post("/api/generate", json=payload)

        t0 = time.monotonic()
        try:
            resp = await self._cancellable(_do(), token)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise self._unavailable(exc) from exc
        if resp.status_code == 404:
            raise self._not_installed(model)
        if resp.status_code >= 400:
            raise AppError(ErrorCode.LLM_BAD_RESPONSE, f"Ollama could not load '{model}' (HTTP {resp.status_code})",
                           recoverable=True, details={"model": model})
        try:
            load_s = float(resp.json().get("load_duration", 0)) / 1e9
        except (ValueError, AttributeError, TypeError):
            load_s = 0.0
        log.info("llm preload", extra=ctx(model=model, load_seconds=round(load_s, 2),
                                          seconds=round(time.monotonic() - t0, 2)))
        return load_s

    async def loaded_models(self, token: CancelToken | None = None) -> list[str]:
        """Models currently resident in Ollama's memory (``/api/ps``)."""

        async def _do() -> httpx.Response:
            async with self._client(timeout=min(self.timeout, 10.0)) as client:
                return await client.get("/api/ps")

        try:
            resp = await self._cancellable(_do(), token)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise self._unavailable(exc) from exc
        if resp.status_code >= 400:
            return []
        try:
            models = resp.json().get("models", [])
        except (ValueError, AttributeError):
            return []
        return [str(m.get("name") or m.get("model")) for m in models if isinstance(m, dict)]

    async def unload(self, model: str, token: CancelToken | None = None) -> bool:
        """Ask Ollama to free ``model`` now (``keep_alive: 0``). Returns True if it was loaded."""
        if not any(_model_matches(model, n) for n in await self.loaded_models(token)):
            return False

        async def _do() -> httpx.Response:
            async with self._client(timeout=min(self.timeout, 30.0)) as client:
                return await client.post("/api/generate", json={"model": model, "keep_alive": 0, "think": False})

        try:
            await self._cancellable(_do(), token)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise self._unavailable(exc) from exc
        log.info("llm unloaded", extra=ctx(model=model))
        return True

    async def ensure_model(self, model: str, token: CancelToken | None = None) -> None:
        names = await self.list_models(token)
        if not any(_model_matches(model, n) for n in names):
            log.warning("llm model missing", extra=ctx(model=model, installed=names))
            raise self._not_installed(model)

    async def chat_json(
        self,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        *,
        images: list[bytes] | None = None,
        temperature: float = 0.2,
        token: CancelToken | None = None,
    ) -> dict[str, Any]:
        """Structured chat. Returns the parsed JSON object; ``LLM_BAD_RESPONSE`` after one failed retry."""
        required = [k for k in schema.get("required", []) if isinstance(k, str)]
        last_problem = ""
        last_snippet = ""
        for attempt, temp in enumerate((temperature, 0.0)):
            t0 = time.monotonic()
            data = await self._post_chat(self._payload(model, system, user, temp, images, schema), token)
            content = str(data["message"].get("content") or "")
            elapsed = time.monotonic() - t0
            log.info(
                "llm chat_json",
                extra=ctx(
                    model=model,
                    attempt=attempt + 1,
                    seconds=round(elapsed, 2),
                    prompt_tokens=data.get("prompt_eval_count"),
                    output_tokens=data.get("eval_count"),
                    done_reason=data.get("done_reason"),
                ),
            )
            try:
                parsed = json.loads(_strip_reasoning(content))
            except json.JSONDecodeError as exc:
                last_problem = f"invalid JSON ({exc.msg} at char {exc.pos})"
                last_snippet = content[:400]
            else:
                if not isinstance(parsed, dict):
                    last_problem = f"top-level JSON value is {type(parsed).__name__}, expected object"
                    last_snippet = content[:400]
                else:
                    missing = [k for k in required if k not in parsed]
                    if not missing:
                        return parsed
                    last_problem = f"missing required keys: {', '.join(missing)}"
                    last_snippet = content[:400]
            log.warning(
                "llm returned unusable JSON",
                extra=ctx(model=model, attempt=attempt + 1, problem=last_problem),
            )
        raise AppError(
            ErrorCode.LLM_BAD_RESPONSE,
            f"The LLM returned an unusable answer twice: {last_problem}",
            recoverable=True,
            details={"model": model, "snippet": last_snippet},
        )

    async def chat_text(
        self,
        model: str,
        system: str,
        user: str,
        *,
        temperature: float = 0.3,
        token: CancelToken | None = None,
    ) -> str:
        t0 = time.monotonic()
        data = await self._post_chat(self._payload(model, system, user, temperature, None, None), token)
        log.info(
            "llm chat_text",
            extra=ctx(
                model=model,
                seconds=round(time.monotonic() - t0, 2),
                prompt_tokens=data.get("prompt_eval_count"),
                output_tokens=data.get("eval_count"),
            ),
        )
        return _strip_reasoning(str(data["message"].get("content") or ""))
