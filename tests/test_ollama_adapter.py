"""Ollama adapter wire-format test via httpx.MockTransport — request translation,
response parsing, the warm-keep/output-cap options, and availability signalling
(offline / model-not-pulled -> ModelUnavailable so the gateway can react)."""

from __future__ import annotations

import json
import sys
from typing import Any

import httpx
import pytest

from core.models.gateway import ChatMessage, ModelUnavailable
from core.models import ollama_adapter
from core.models.ollama_adapter import OllamaAdapter

_REAL_FREE_MEMORY = ollama_adapter.free_memory_mb  # before the fixture patches it

@pytest.fixture(autouse=True)
def _plenty_of_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real box may be short on RAM; tests must not depend on it.
    monkeypatch.setattr(ollama_adapter, "free_memory_mb", lambda: 64_000)

TOOLS = [
    {
        "name": "fs_read",
        "description": "read a file",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
    }
]


def _mock(body: dict[str, Any], captured: dict[str, Any]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


async def test_request_body_and_response_parsing() -> None:
    captured: dict[str, Any] = {}
    adapter = OllamaAdapter(
        "http://localhost:11434", "llama3.2",
        transport=_mock({"message": {"content": "hello there"}}, captured),
    )
    resp = await adapter.complete("be nice", [ChatMessage(role="user", text="hi")], TOOLS)

    body = captured["body"]
    assert body["messages"][0] == {"role": "system", "content": "be nice"}
    assert body["keep_alive"] == "30m"  # stays resident: no cold reloads between turns
    assert body["options"]["num_predict"] == 512  # reply length capped for latency
    assert body["tools"][0]["function"]["name"] == "fs_read"
    assert resp.text == "hello there"
    assert resp.tool_calls == []


async def test_tool_call_parsing() -> None:
    captured: dict[str, Any] = {}
    adapter = OllamaAdapter(
        "http://localhost:11434", "llama3.2",
        transport=_mock(
            {"message": {"content": "",
                         "tool_calls": [{"function": {"name": "fs_read",
                                                      "arguments": {"path": "a.txt"}}}]}},
            captured,
        ),
    )
    resp = await adapter.complete("sys", [ChatMessage(role="user", text="read a.txt")], TOOLS)
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "fs_read"
    assert resp.tool_calls[0].arguments == {"path": "a.txt"}


async def test_offline_becomes_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    adapter = OllamaAdapter("http://localhost:11434", "llama3.2",
                            transport=httpx.MockTransport(handler))
    with pytest.raises(ModelUnavailable) as ei:
        await adapter.complete("sys", [ChatMessage(role="user", text="hi")], [])
    assert "not running" in ei.value.reason


async def test_model_not_pulled_becomes_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    adapter = OllamaAdapter("http://localhost:11434", "llama3.2",
                            transport=httpx.MockTransport(handler))
    with pytest.raises(ModelUnavailable) as ei:
        await adapter.complete("sys", [ChatMessage(role="user", text="hi")], [])
    assert "not pulled" in ei.value.reason
    assert "ollama pull llama3.2" in ei.value.reason


async def test_the_context_window_is_set_explicitly() -> None:
    """Left unset, Ollama uses 4096 tokens and silently drops older messages."""
    captured: dict[str, Any] = {}
    adapter = OllamaAdapter(
        "http://localhost:11434", "llama3.2", num_ctx=9000,
        transport=_mock({"message": {"content": "hi"}}, captured),
    )
    await adapter.complete("sys", [ChatMessage(role="user", text="hi")], [])
    assert captured["body"]["options"]["num_ctx"] == 9000


async def _answer_with(*replies: httpx.Response) -> tuple[Any, list[dict[str, Any]]]:
    queue, bodies = list(replies), []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return queue.pop(0)

    adapter = OllamaAdapter("http://localhost:11434", "llama3.2",
                            transport=httpx.MockTransport(handler))
    return await adapter.complete("sys", [ChatMessage(role="user", text="hi")], TOOLS), bodies


LOOP = "the answer is not correct " * 30


async def test_a_looping_local_reply_is_resampled_without_tools() -> None:
    resp, bodies = await _answer_with(
        httpx.Response(200, json={"message": {"content": LOOP}}),
        httpx.Response(200, json={"message": {"content": "It is 7."}}),
    )
    assert resp.text == "It is 7."
    assert len(bodies) == 2 and "tools" not in bodies[1]
    assert bodies[1]["options"]["repeat_penalty"] > bodies[0]["options"]["repeat_penalty"]
    assert bodies[1]["options"]["num_ctx"] == bodies[0]["options"]["num_ctx"]  # no model reload
    assert any("re-sampled" in n for n in resp.notes)


async def test_a_failed_resample_keeps_the_first_reply() -> None:
    resp, _ = await _answer_with(
        httpx.Response(200, json={"message": {"content": LOOP}}), httpx.Response(500)
    )
    assert resp.text == LOOP


async def test_a_local_restart_after_the_answer_is_trimmed() -> None:
    answer = (
        "Call the smaller number x, so the larger is 2x + 1. They sum to 106, which gives "
        "3x + 1 = 106. Subtracting one from both sides leaves 3x = 105, and dividing by "
        "three gives x = 35. The larger is then 71. The numbers are 35 and 71."
    )
    resp, bodies = await _answer_with(
        httpx.Response(
            200, json={"message": {"content": f"{answer}\n\nLet's try another approach. Try 3."}}
        ),
    )
    assert resp.text == answer
    assert len(bodies) == 1


def _guarded(loaded: list[str], captured: dict[str, Any], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            return httpx.Response(
                200, json={"models": [{"name": n, "context_length": 4096} for n in loaded]}
            )
        captured["body"] = json.loads(request.content)
        return httpx.Response(status, json={"message": {"content": "ok"}})

    return httpx.MockTransport(handler)


def _adapter(transport: httpx.MockTransport) -> OllamaAdapter:
    return OllamaAdapter("http://localhost:11434", "llama3.2", transport=transport, num_ctx=12288)


@pytest.mark.parametrize(
    ("free", "loaded", "want_ctx"),
    [
        (2000, [], 4096),  # tight: load with a smaller window instead of crashing
        (1000, ["llama3.2:latest"], 4096),  # already resident: keep the window it holds, no reload
    ],
)
async def test_low_memory_shrinks_the_window(
    monkeypatch: pytest.MonkeyPatch, free: int, loaded: list[str], want_ctx: int
) -> None:
    monkeypatch.setattr(ollama_adapter, "free_memory_mb", lambda: free)
    captured: dict[str, Any] = {}
    await _adapter(_guarded(loaded, captured)).complete("s", [ChatMessage(role="user", text="hi")], [])
    assert captured["body"]["options"]["num_ctx"] == want_ctx


async def test_too_little_memory_refuses_without_calling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ollama_adapter, "free_memory_mb", lambda: 1000)
    captured: dict[str, Any] = {}
    with pytest.raises(ModelUnavailable, match="1000 MB"):
        await _adapter(_guarded([], captured)).complete("s", [ChatMessage(role="user", text="hi")], [])
    assert "body" not in captured  # Ollama was never asked to load


async def test_runner_crash_is_unavailable_not_a_raw_500() -> None:
    with pytest.raises(ModelUnavailable, match="runner failed"):
        await _adapter(_guarded([], {}, status=500)).complete(
            "s", [ChatMessage(role="user", text="hi")], []
        )


def test_free_memory_reads_on_this_platform() -> None:
    free = _REAL_FREE_MEMORY()
    assert free is None or free > 0  # None only where the platform gives no reading
    if sys.platform in ("win32", "linux"):
        assert free is not None


async def test_timeout_is_not_reported_as_not_running() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ModelUnavailable, match="timed out"):
        await _adapter(httpx.MockTransport(handler)).complete(
            "s", [ChatMessage(role="user", text="hi")], []
        )
