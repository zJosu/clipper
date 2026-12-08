"""Unit tests for LLMClient using httpx.MockTransport (no network)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

import httpx
import pytest

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.services.llm import LLMClient, _model_matches, _strip_reasoning

SCHEMA = {"type": "object", "properties": {"moments": {"type": "array"}}, "required": ["moments"]}


def _chat_reply(content: str) -> dict[str, Any]:
    return {"model": "m", "message": {"role": "assistant", "content": content}, "done": True,
            "eval_count": 10, "prompt_eval_count": 20}


class Recorder:
    def __init__(self, replies: list[httpx.Response | Exception]) -> None:
        self.replies = replies
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append({"path": request.url.path, "body": body})
        r = self.replies[min(len(self.requests) - 1, len(self.replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r


def _client(rec: Any) -> LLMClient:
    return LLMClient("http://ollama.test", 30.0, transport=httpx.MockTransport(rec))


async def test_chat_json_payload_and_parse() -> None:
    rec = Recorder([httpx.Response(200, json=_chat_reply('{"moments": [{"a": 1}]}'))])
    out = await _client(rec).chat_json("qwen3.5:9b", "sys", "usr", SCHEMA, images=[b"\x89PNG"], temperature=0.4)
    assert out == {"moments": [{"a": 1}]}
    body = rec.requests[0]["body"]
    assert rec.requests[0]["path"] == "/api/chat"
    assert body["think"] is False and body["stream"] is False
    assert body["format"] == SCHEMA
    assert body["options"] == {"temperature": 0.4, "num_ctx": 16384}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1]["images"] == [base64.b64encode(b"\x89PNG").decode()]


async def test_chat_json_retries_once_with_temperature_zero() -> None:
    rec = Recorder([
        httpx.Response(200, json=_chat_reply("not json {")),
        httpx.Response(200, json=_chat_reply('```json\n{"moments": []}\n```')),
    ])
    out = await _client(rec).chat_json("m", "s", "u", SCHEMA)
    assert out == {"moments": []}
    assert [r["body"]["options"]["temperature"] for r in rec.requests] == [0.2, 0.0]


async def test_chat_json_missing_keys_twice_is_bad_response() -> None:
    rec = Recorder([httpx.Response(200, json=_chat_reply('{"other": 1}'))])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_json("m", "s", "u", SCHEMA)
    assert ei.value.code == ErrorCode.LLM_BAD_RESPONSE and ei.value.recoverable
    assert "moments" in ei.value.message
    assert len(rec.requests) == 2


async def test_connect_error_is_unavailable() -> None:
    rec = Recorder([httpx.ConnectError("refused")])
    with pytest.raises(AppError) as ei:
        await _client(rec).list_models()
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE and ei.value.recoverable
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_text("m", "s", "u")
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE


async def test_read_timeout_is_unavailable() -> None:
    rec = Recorder([httpx.ReadTimeout("slow")])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_json("m", "s", "u", SCHEMA)
    assert ei.value.code == ErrorCode.LLM_UNAVAILABLE and "did not answer" in ei.value.message


async def test_ensure_model() -> None:
    tags = {"models": [{"name": "qwen3.5:9b"}, {"name": "llava:latest"}]}
    rec = Recorder([httpx.Response(200, json=tags)])
    client = _client(rec)
    assert await client.list_models() == ["qwen3.5:9b", "llava:latest"]
    await client.ensure_model("qwen3.5:9b")
    await client.ensure_model("llava")
    with pytest.raises(AppError) as ei:
        await client.ensure_model("gemma3:4b")
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED and ei.value.recoverable
    assert "ollama pull gemma3:4b" in ei.value.message


async def test_chat_404_is_model_not_installed() -> None:
    rec = Recorder([httpx.Response(404, json={"error": "model 'x' not found"})])
    with pytest.raises(AppError) as ei:
        await _client(rec).chat_text("x", "s", "u")
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED


async def test_chat_text_strips_think() -> None:
    rec = Recorder([httpx.Response(200, json=_chat_reply("<think>hmm</think>\nHola mundo"))])
    assert await _client(rec).chat_text("m", "s", "u") == "Hola mundo"
    assert "format" not in rec.requests[0]["body"]


async def test_cancellation_aborts_request_quickly() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200, json=_chat_reply("{}"))

    token = CancelToken()
    client = LLMClient("http://ollama.test", 30.0, transport=httpx.MockTransport(slow))
    loop = asyncio.get_running_loop()
    loop.call_later(0.3, token.cancel)
    t0 = time.monotonic()
    with pytest.raises(AppError) as ei:
        await client.chat_json("m", "s", "u", SCHEMA, token=token)
    assert ei.value.code == ErrorCode.CANCELLED
    assert time.monotonic() - t0 < 1.5


def test_helpers() -> None:
    assert _model_matches("qwen3.5:9b", "qwen3.5:9b")
    assert _model_matches("llava", "llava:latest")
    assert not _model_matches("qwen3.5", "qwen3.5:9b")
    assert _strip_reasoning("<think>x</think>```json\n{}\n```") == "{}"


async def test_keep_alive_is_sent_and_configurable() -> None:
    rec = Recorder([httpx.Response(200, json=_chat_reply('{"moments": []}'))])
    await _client(rec).chat_json("m", "s", "u", SCHEMA)
    assert rec.requests[0]["body"]["keep_alive"] == "15m"  # Settings.llm_keep_alive default
    rec2 = Recorder([httpx.Response(200, json=_chat_reply("hi"))])
    client = LLMClient("http://ollama.test", 30.0, transport=httpx.MockTransport(rec2), keep_alive="")
    await client.chat_text("m", "s", "u")
    assert "keep_alive" not in rec2.requests[0]["body"]


async def test_preload_uses_same_context_and_reports_load_time() -> None:
    rec = Recorder([httpx.Response(200, json={"model": "m", "done": True, "load_duration": 9_500_000_000})])
    load_s = await _client(rec).preload("qwen3.5:9b")
    assert load_s == pytest.approx(9.5)
    req = rec.requests[0]
    assert req["path"] == "/api/generate"
    assert req["body"]["think"] is False
    assert req["body"]["prompt"] == "" and req["body"]["options"] == {"num_ctx": 16384}
    assert req["body"]["keep_alive"] == "15m"
    with pytest.raises(AppError) as ei:
        await _client(Recorder([httpx.Response(404, json={"error": "model not found"})])).preload("x")
    assert ei.value.code == ErrorCode.MODEL_NOT_INSTALLED
    with pytest.raises(AppError) as ei2:
        await _client(Recorder([httpx.ConnectError("refused")])).preload("x")
    assert ei2.value.code == ErrorCode.LLM_UNAVAILABLE


async def test_unload_only_when_loaded() -> None:
    ps = httpx.Response(200, json={"models": [{"name": "qwen3.5:9b", "size": 1}]})
    rec = Recorder([ps, httpx.Response(200, json={"done": True})])
    assert await _client(rec).unload("qwen3.5:9b") is True
    assert [r["path"] for r in rec.requests] == ["/api/ps", "/api/generate"]
    assert rec.requests[1]["body"] == {"model": "qwen3.5:9b", "keep_alive": 0, "think": False}
    rec2 = Recorder([httpx.Response(200, json={"models": []})])
    assert await _client(rec2).unload("qwen3.5:9b") is False
    assert [r["path"] for r in rec2.requests] == ["/api/ps"]
