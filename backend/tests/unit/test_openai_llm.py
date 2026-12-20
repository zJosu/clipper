"""Unit tests for the optional OpenAI provider (httpx.MockTransport, no network, no real key)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.db import session_scope
from app.schemas.settings import AppSettings
from app.services import openai_llm
from app.services.openai_llm import OpenAIClient
from app.services.semantic import WINDOW_S, plan_windows

pytest_plugins = ["tests.app_fakes"]

SCHEMA = {"type": "object", "properties": {"moments": {"type": "array"}}, "required": ["moments"]}


def _reply(text: str, *, status: str = "completed", reason: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": status,
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": text}]},
        ],
        "usage": {"input_tokens": 120, "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 10}},
    }
    if reason:
        out["incomplete_details"] = {"reason": reason}
    return out


def _err(status: int, code: str, message: str = "boom", param: str | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message, "param": param,
                                                  "type": "invalid_request_error"}})


class Recorder:
    def __init__(self, replies: list[httpx.Response | Exception]) -> None:
        self.replies = replies
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append({"path": request.url.path, "method": request.method, "body": body,
                              "auth": request.headers.get("authorization")})
        r = self.replies[min(len(self.requests) - 1, len(self.replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r


def _client(rec: Any, key: str = "sk-test", effort: str | None = "low") -> OpenAIClient:
    return OpenAIClient(key, "https://openai.test/v1", 30.0, reasoning_effort=effort,
                        transport=httpx.MockTransport(rec))


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_s: float) -> None:
        return None

    monkeypatch.setattr(openai_llm, "_sleep", instant)


async def test_chat_json_request_shape_and_parse() -> None:
    rec = Recorder([httpx.Response(200, json=_reply('{"moments": [{"a": 1}]}'))])
    client = _client(rec)
    out = await client.chat_json("gpt-x", "sys", "usr", SCHEMA, images=[b"\xff\xd8jpeg"], temperature=0.4)
    assert out == {"moments": [{"a": 1}]}
    req = rec.requests[0]
    assert req["path"] == "/v1/responses" and req["auth"] == "Bearer sk-test"
    body = req["body"]
    assert body["model"] == "gpt-x" and body["instructions"] == "sys" and body["store"] is False
    assert "temperature" not in body  # reasoning models reject sampling parameters
    assert body["reasoning"] == {"effort": "low"}
    assert body["text"]["format"] == {"type": "json_schema", "name": "clipper_output", "schema": SCHEMA,
                                      "strict": False}
    content = body["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": "usr"}
    assert content[1]["type"] == "input_image" and content[1]["detail"] == "low"
    assert content[1]["image_url"].startswith("data:image/jpeg;base64,")
    assert (client.input_tokens, client.output_tokens) == (120, 30)


async def test_chat_json_retries_with_bigger_budget_after_truncation() -> None:
    rec = Recorder([
        httpx.Response(200, json=_reply('{"moments": [', status="incomplete", reason="max_output_tokens")),
        httpx.Response(200, json=_reply('{"moments": []}')),
    ])
    assert await _client(rec).chat_json("gpt-x", "s", "u", SCHEMA) == {"moments": []}
    first, second = (r["body"]["max_output_tokens"] for r in rec.requests)
    assert second == first * 2


async def test_chat_json_fails_after_two_unusable_replies() -> None:
    rec = Recorder([httpx.Response(200, json=_reply('{"other": 1}'))])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_json("gpt-x", "s", "u", SCHEMA)
    assert ei.value.code == ErrorCode.LLM_BAD_RESPONSE and "missing required keys: moments" in ei.value.message
    assert len(rec.requests) == 2


async def test_refusal_is_a_bad_response() -> None:
    refusal = {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "refusal", "refusal": "I can't help with that"}]}], "usage": {}}
    rec = Recorder([httpx.Response(200, json=refusal)])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_json("gpt-x", "s", "u", SCHEMA)
    assert ei.value.code == ErrorCode.LLM_BAD_RESPONSE and "refused" in ei.value.message


async def test_rejected_reasoning_effort_is_dropped_and_remembered() -> None:
    rec = Recorder([
        _err(400, "unsupported_value", "Unsupported value: 'low' for reasoning.effort", "reasoning.effort"),
        httpx.Response(200, json=_reply('{"moments": []}')),
        httpx.Response(200, json=_reply('{"moments": []}')),
    ])
    client = _client(rec)
    await client.chat_json("gpt-old", "s", "u", SCHEMA)
    await client.chat_json("gpt-old", "s", "u", SCHEMA)
    assert "reasoning" in rec.requests[0]["body"]
    assert all("reasoning" not in r["body"] for r in rec.requests[1:])


async def test_no_credit_is_recoverable_and_not_retried() -> None:
    rec = Recorder([_err(429, "credit_balance_exhausted", "You have no credits remaining.")])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_json("gpt-x", "s", "u", SCHEMA)
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE and ei.value.recoverable
    assert "no credit" in ei.value.message and len(rec.requests) == 1


async def test_rate_limit_and_5xx_are_retried() -> None:
    rec = Recorder([
        _err(429, "rate_limit_exceeded"),
        httpx.Response(503, text="unavailable"),
        httpx.Response(200, json=_reply('{"moments": []}')),
    ])
    assert await _client(rec).chat_json("gpt-x", "s", "u", SCHEMA) == {"moments": []}
    assert len(rec.requests) == 3


async def test_bad_key_and_unknown_model_errors() -> None:
    with pytest.raises(AppError) as ei:
        await _client(Recorder([_err(401, "invalid_api_key")])).chat_text("gpt-x", "s", "u")
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE and "401" in ei.value.message
    with pytest.raises(AppError) as ei:
        await _client(Recorder([_err(404, "model_not_found")])).chat_text("gpt-nope", "s", "u")
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED and ei.value.details["model"] == "gpt-nope"


async def test_missing_key_fails_before_any_request() -> None:
    rec = Recorder([httpx.Response(200, json={"data": []})])
    with pytest.raises(AppError) as ei:
        await _client(rec, key="").list_models()
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE and "OPENAI_API_KEY" in ei.value.message
    assert rec.requests == []


async def test_key_never_leaks_into_errors() -> None:
    rec = Recorder([_err(401, "invalid_api_key")])
    with pytest.raises(AppError) as ei:
        await _client(rec, key="sk-secret-123").list_models()
    assert "sk-secret-123" not in ei.value.message and "sk-secret-123" not in json.dumps(ei.value.details)


async def test_list_and_ensure_model() -> None:
    rec = Recorder([httpx.Response(200, json={"data": [{"id": "gpt-b"}, {"id": "gpt-a"}]})])
    client = _client(rec)
    assert await client.list_models() == ["gpt-a", "gpt-b"]
    await client.ensure_model("gpt-a")
    with pytest.raises(AppError) as ei:
        await client.ensure_model("gpt-z")
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED
    assert rec.requests[0]["path"] == "/v1/models" and rec.requests[0]["method"] == "GET"


async def test_local_memory_methods_are_noops() -> None:
    client = _client(Recorder([]))
    assert await client.preload("m") == 0.0
    assert await client.loaded_models() == []
    assert await client.unload("m") is False


async def test_cancellation_aborts_the_request() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, json=_reply("{}"))

    client = OpenAIClient("sk-test", "https://openai.test/v1", 60.0, transport=httpx.MockTransport(slow))
    token = CancelToken()
    asyncio.get_running_loop().call_later(0.3, token.cancel)
    with pytest.raises(AppError) as ei:
        await client.chat_text("gpt-x", "s", "u", token=token)
    assert ei.value.code == ErrorCode.CANCELLED


def test_cloud_windows_are_longer() -> None:
    assert OpenAIClient.analysis_window_s > WINDOW_S
    assert len(plan_windows(3600, window_s=OpenAIClient.analysis_window_s)) == 2
    assert len(plan_windows(3600)) > 10


@pytest.mark.usefixtures("app_env")
def test_effective_config_switches_provider_models() -> None:
    from app.services.clips import effective_config, make_llm_client, save_app_settings

    with session_scope() as s:
        cfg = effective_config(s)
        assert cfg.llm_provider == "ollama" and ":" in cfg.llm_model
        assert type(make_llm_client(cfg.llm_provider)).__name__ == "LLMClient"
        save_app_settings(s, AppSettings(llm_provider="openai", openai_llm_model="gpt-a", openai_vision_model="gpt-v"))
        cfg = effective_config(s)
        assert (cfg.llm_provider, cfg.llm_model, cfg.vision_model) == ("openai", "gpt-a", "gpt-v")
        assert isinstance(make_llm_client(cfg.llm_provider), OpenAIClient)
        save_app_settings(s, AppSettings(llm_provider="openai", vision_enabled=False))
        assert effective_config(s).vision_model is None
