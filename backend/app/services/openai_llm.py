"""Async client for the OpenAI Responses API (``/v1/models``, ``/v1/responses``), optional cloud LLM provider.

Drop-in replacement for :class:`app.services.llm.LLMClient` (same public methods), so the pipeline, publish
texts, hooks and translations work unchanged when Settings → AI provider is "OpenAI":

* ``chat_json`` sends ``text.format`` = JSON Schema (non-strict: Clipper's schemas use optional keys), validates
  the required top-level keys and retries once with a larger output budget when the reply is unusable.
* Reasoning models reject ``temperature``, so it is never sent; depth is set with ``reasoning.effort`` (default
  ``low``). A model that rejects that value is retried once without the ``reasoning`` field.
* Images go as ``input_image`` data URLs with ``detail: "low"`` (~100 tokens per 384 px keyframe).
* Requests are cancellable like the Ollama client (the HTTP request is aborted when the job is cancelled).
* Rate limits (429 without ``insufficient_quota``) and 5xx are retried with backoff; a missing/invalid key,
  an account without credit and network problems map to ``LLM_UNAVAILABLE`` (recoverable: *Retry* /
  *Continue without LLM*), an unknown model to ``MODEL_NOT_INSTALLED``.
* ``preload`` / ``unload`` / ``loaded_models`` are no-ops: nothing runs locally.

The API key is never logged or put in error details.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

import httpx

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.logging_setup import ctx
from app.services.llm import LLMClient, _strip_reasoning

log = logging.getLogger(__name__)

PROVIDER = "openai"
# Transcript windows sent per request. Cloud models take long contexts quickly, so a 30 min window (~6-9k
# tokens of speech plus scene/audio annotations) replaces ~8 local 4 min windows and lets the model compare
# moments across the whole part instead of window by window.
ANALYSIS_WINDOW_S = 1800.0
DEFAULT_MAX_OUTPUT_TOKENS = 16000
RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}
MAX_TRANSIENT_RETRIES = 3
SCHEMA_NAME = "clipper_output"
_sleep = asyncio.sleep  # backoff waits (patched in tests)
NO_CREDIT_CODES = {"insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"}


class OpenAIClient:
    """Thin, cancellable OpenAI client with the public interface of ``LLMClient``."""

    provider = PROVIDER
    analysis_window_s = ANALYSIS_WINDOW_S

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        *,
        reasoning_effort: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        if api_key is None and settings.openai_api_key is not None:
            api_key = settings.openai_api_key.get_secret_value().strip()
        self._api_key = api_key or ""
        self.base_url = (base_url or settings.openai_base_url).rstrip("/")
        self.timeout = float(timeout if timeout is not None else settings.openai_timeout_s)
        self.reasoning_effort: str | None = (
            reasoning_effort if reasoning_effort is not None else settings.openai_reasoning_effort
        ) or None
        self._transport = transport  # injectable for tests (httpx.MockTransport)
        self._no_reasoning_models: set[str] = set()
        self.input_tokens = 0
        self.output_tokens = 0

    # ------------------------------------------------------------------ plumbing
    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        t = self.timeout if timeout is None else timeout
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(t, connect=min(10.0, t)),
            transport=self._transport,
            headers={"Authorization": f"Bearer {self._api_key}"},
        )

    def _require_key(self) -> None:
        if not self._api_key:
            raise AppError(
                ErrorCode.LLM_UNAVAILABLE,
                "No OpenAI API key configured. Add OPENAI_API_KEY=... to the .env file in the Clipper folder and "
                "restart, or switch the AI provider back to Local (Ollama) in Settings.",
                recoverable=True,
                details={"provider": PROVIDER},
            )

    def _unavailable(self, exc: Exception) -> AppError:
        if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
            msg = f"OpenAI did not answer within {self.timeout:.0f} s."
        else:
            msg = "Cannot reach the OpenAI API. Check the internet connection and retry, or continue without the LLM."
        return AppError(ErrorCode.LLM_UNAVAILABLE, msg, recoverable=True,
                        details={"provider": PROVIDER, "error": type(exc).__name__})

    @staticmethod
    def _error_info(resp: httpx.Response) -> tuple[str, str, str]:
        """(code, param, message) of an OpenAI error body; empty strings when absent."""
        try:
            err = resp.json().get("error") or {}
        except (ValueError, AttributeError):
            return "", "", resp.text[:300]
        if not isinstance(err, dict):
            return "", "", str(err)[:300]
        return str(err.get("code") or err.get("type") or ""), str(err.get("param") or ""), str(
            err.get("message") or "")[:500]

    def _http_error(self, resp: httpx.Response, model: str | None) -> AppError:
        code, _param, message = self._error_info(resp)
        status = resp.status_code
        details: dict[str, Any] = {"provider": PROVIDER, "status": status, "code": code}
        if status == 401:
            return AppError(ErrorCode.LLM_UNAVAILABLE,
                            "OpenAI rejected the API key (401). Check OPENAI_API_KEY in the .env file.",
                            recoverable=True, details=details)
        if status == 429 and code in NO_CREDIT_CODES:
            return AppError(ErrorCode.LLM_UNAVAILABLE,
                            "Your OpenAI account has no credit left. Add credit at "
                            "platform.openai.com → Settings → Billing and retry, or continue without the LLM.",
                            recoverable=True, details=details)
        if status == 404 or code == "model_not_found":
            name = model or "?"
            return AppError(ErrorCode.MODEL_NOT_INSTALLED,
                            f"The model '{name}' is not available to your OpenAI key. Choose another model in "
                            "Settings → AI provider and retry.",
                            recoverable=True, details={**details, "model": name})
        if status == 429 or status >= 500:
            return AppError(ErrorCode.LLM_UNAVAILABLE,
                            f"OpenAI is busy or failing (HTTP {status}): {message or 'no details'}",
                            recoverable=True, details=details)
        return AppError(ErrorCode.LLM_BAD_RESPONSE, f"OpenAI returned HTTP {status}: {message or 'unknown error'}",
                        recoverable=True, details={**details, "model": model})

    async def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None,
                       token: CancelToken | None = None, timeout: float | None = None,
                       model: str | None = None) -> httpx.Response:
        """One HTTP call with backoff on rate limits / 5xx. Non-retryable errors are returned to the caller."""
        self._require_key()
        delay = 2.0
        for attempt in range(MAX_TRANSIENT_RETRIES + 1):
            if token is not None:
                token.raise_if_cancelled()

            async def _do() -> httpx.Response:
                async with self._client(timeout) as client:
                    return await client.request(method, path, json=json_body)

            try:
                resp = await LLMClient._cancellable(_do(), token)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                if attempt < MAX_TRANSIENT_RETRIES and not isinstance(exc, httpx.TimeoutException):
                    await _sleep(delay)
                    delay *= 2
                    continue
                raise self._unavailable(exc) from exc
            code, _, _ = self._error_info(resp) if resp.status_code >= 400 else ("", "", "")
            retryable = resp.status_code in RETRY_STATUSES and code not in NO_CREDIT_CODES
            if retryable and attempt < MAX_TRANSIENT_RETRIES:
                try:
                    wait = float(resp.headers.get("retry-after", delay))
                except ValueError:
                    wait = delay
                log.info("openai transient error, retrying",
                         extra=ctx(status=resp.status_code, model=model, attempt=attempt + 1, wait=wait))
                await _sleep(min(max(wait, 0.5), 30.0))
                delay *= 2
                continue
            return resp
        raise AssertionError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ public API (same as LLMClient)
    async def list_models(self, token: CancelToken | None = None) -> list[str]:
        """Model ids available to this key. ``LLM_UNAVAILABLE`` when the key or the network fails."""
        resp = await self._request("GET", "/models", token=token, timeout=min(self.timeout, 20.0))
        if resp.status_code >= 400:
            raise self._http_error(resp, None)
        try:
            data = resp.json().get("data", [])
        except (ValueError, AttributeError) as exc:
            raise AppError(ErrorCode.LLM_UNAVAILABLE, "Unexpected reply from OpenAI /models",
                           recoverable=True, details={"provider": PROVIDER}) from exc
        return sorted(str(m["id"]) for m in data if isinstance(m, dict) and m.get("id"))

    async def ensure_model(self, model: str, token: CancelToken | None = None) -> None:
        if model not in await self.list_models(token):
            raise AppError(ErrorCode.MODEL_NOT_INSTALLED,
                           f"The model '{model}' is not available to your OpenAI key. Choose another model in "
                           "Settings → AI provider and retry.",
                           recoverable=True, details={"provider": PROVIDER, "model": model})

    async def preload(self, model: str, token: CancelToken | None = None) -> float:
        return 0.0

    async def loaded_models(self, token: CancelToken | None = None) -> list[str]:
        return []

    async def unload(self, model: str, token: CancelToken | None = None) -> bool:
        return False

    def _body(self, model: str, system: str, user: str, images: list[bytes] | None,
              schema: dict[str, Any] | None, max_output_tokens: int) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": user}]
        for img in images or []:
            content.append({"type": "input_image", "detail": "low",
                            "image_url": "data:image/jpeg;base64," + base64.b64encode(img).decode("ascii")})
        body: dict[str, Any] = {
            "model": model,
            "instructions": system,
            "input": [{"role": "user", "content": content}],
            "max_output_tokens": max_output_tokens,
            "store": False,
        }
        if self.reasoning_effort and model not in self._no_reasoning_models:
            body["reasoning"] = {"effort": self.reasoning_effort}
        if schema is not None:
            body["text"] = {"format": {"type": "json_schema", "name": SCHEMA_NAME, "schema": schema,
                                       "strict": False}}
        return body

    async def _respond(self, body: dict[str, Any], token: CancelToken | None) -> dict[str, Any]:
        model = str(body["model"])
        resp = await self._request("POST", "/responses", json_body=body, token=token, model=model)
        if resp.status_code == 400 and "reasoning" in body:
            _code, param, message = self._error_info(resp)
            if "reasoning" in param or "reasoning" in message.lower():
                # this model does not take that effort value (or no reasoning at all): remember and retry
                self._no_reasoning_models.add(model)
                log.info("openai model rejects reasoning effort; retrying without it",
                         extra=ctx(model=model, effort=self.reasoning_effort))
                body = {k: v for k, v in body.items() if k != "reasoning"}
                resp = await self._request("POST", "/responses", json_body=body, token=token, model=model)
        if resp.status_code >= 400:
            raise self._http_error(resp, model)
        try:
            data = resp.json()
        except ValueError as exc:
            raise AppError(ErrorCode.LLM_BAD_RESPONSE, "OpenAI returned a non-JSON HTTP body",
                           recoverable=True, details={"provider": PROVIDER}) from exc
        if not isinstance(data, dict):
            raise AppError(ErrorCode.LLM_BAD_RESPONSE, "OpenAI reply is not an object", recoverable=True)
        usage = data.get("usage") or {}
        self.input_tokens += int(usage.get("input_tokens") or 0)
        self.output_tokens += int(usage.get("output_tokens") or 0)
        return data

    @staticmethod
    def _output_text(data: dict[str, Any]) -> tuple[str, str]:
        """(text, problem). ``problem`` is non-empty for refusals and truncated replies."""
        texts: list[str] = []
        refusal = ""
        for item in data.get("output") or []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "output_text":
                    texts.append(str(part.get("text") or ""))
                elif part.get("type") == "refusal":
                    refusal = str(part.get("refusal") or "refused")
        text = "".join(texts)
        if refusal and not text:
            return "", f"the model refused: {refusal[:200]}"
        if data.get("status") == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason") or "unknown"
            return text, f"reply incomplete ({reason})"
        return text, ""

    def _log_call(self, kind: str, model: str, data: dict[str, Any], t0: float, attempt: int = 1) -> None:
        usage = data.get("usage") or {}
        log.info(
            f"llm {kind}",
            extra=ctx(
                provider=PROVIDER,
                model=model,
                attempt=attempt,
                seconds=round(time.monotonic() - t0, 2),
                prompt_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
                reasoning_tokens=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
                status=data.get("status"),
            ),
        )

    async def chat_json(
        self,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        *,
        images: list[bytes] | None = None,
        temperature: float = 0.2,  # accepted for interface parity; reasoning models reject sampling params
        token: CancelToken | None = None,
    ) -> dict[str, Any]:
        """Structured reply as a dict; ``LLM_BAD_RESPONSE`` after one failed retry."""
        required = [k for k in schema.get("required", []) if isinstance(k, str)]
        last_problem = ""
        last_snippet = ""
        for attempt, max_out in enumerate((DEFAULT_MAX_OUTPUT_TOKENS, DEFAULT_MAX_OUTPUT_TOKENS * 2)):
            t0 = time.monotonic()
            data = await self._respond(self._body(model, system, user, images, schema, max_out), token)
            self._log_call("chat_json", model, data, t0, attempt + 1)
            content, problem = self._output_text(data)
            if not problem:
                try:
                    parsed = json.loads(_strip_reasoning(content))
                except json.JSONDecodeError as exc:
                    problem = f"invalid JSON ({exc.msg} at char {exc.pos})"
                else:
                    if not isinstance(parsed, dict):
                        problem = f"top-level JSON value is {type(parsed).__name__}, expected object"
                    else:
                        missing = [k for k in required if k not in parsed]
                        if not missing:
                            return parsed
                        problem = f"missing required keys: {', '.join(missing)}"
            last_problem, last_snippet = problem, content[:400]
            log.warning("llm returned unusable JSON",
                        extra=ctx(provider=PROVIDER, model=model, attempt=attempt + 1, problem=problem))
        raise AppError(
            ErrorCode.LLM_BAD_RESPONSE,
            f"The LLM returned an unusable answer twice: {last_problem}",
            recoverable=True,
            details={"provider": PROVIDER, "model": model, "snippet": last_snippet},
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
        data = await self._respond(self._body(model, system, user, None, None, DEFAULT_MAX_OUTPUT_TOKENS), token)
        self._log_call("chat_text", model, data, t0)
        text, problem = self._output_text(data)
        if problem and not text:
            raise AppError(ErrorCode.LLM_BAD_RESPONSE, f"OpenAI gave no text: {problem}", recoverable=True,
                           details={"provider": PROVIDER, "model": model})
        return _strip_reasoning(text)
