"""Claude through the login on this computer: no key, no hands of its own, never T0."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.cost.governor import price_for
from core.events.schema import Tier
from core.models import claude_adapter
from core.models.claude_adapter import ClaudeAdapter
from core.models.gateway import ChatMessage, ModelGateway, ModelUnavailable, RoutingMeta, ToolCall

TOOL = {"name": "fs_read", "description": "read a file", "input_schema": {"type": "object"}}


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"answer": {"result": "Two, sir.", "is_error": False}}

    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        system = Path(argv[argv.index("--system-prompt-file") + 1]).read_text("utf-8")
        seen.update(argv=argv, system=system, prompt=kw["input"].decode(), env=kw["env"])
        return subprocess.CompletedProcess(argv, 0, json.dumps(seen["answer"]).encode(), b"")

    monkeypatch.setattr(claude_adapter.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(claude_adapter.subprocess, "run", run)
    return seen


async def test_it_uses_the_login_and_has_no_hands(
    claude: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-would-be-billed")
    resp = await ClaudeAdapter().complete("Be dry.", [ChatMessage("user", "1+1?")], [])
    assert resp.text == "Two, sir." and not resp.untrusted
    assert "ANTHROPIC_API_KEY" not in claude["env"]
    argv = claude["argv"]
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
    assert (claude["system"], claude["prompt"]) == ("Be dry.", "1+1?")
    assert price_for("claude", "sonnet")[0].cost(10**6, 10**6) == 0  # the plan already paid


async def test_it_asks_for_our_tools_and_reads_their_results(claude: dict[str, Any]) -> None:
    claude["answer"]["result"] = (
        '```json\n{"tool_calls": [{"name": "fs_read", "arguments": {"path": "a.txt"}}]}\n```'
    )
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "read a.txt")], [TOOL])
    [call] = resp.tool_calls
    assert (call.name, call.arguments, resp.text) == ("fs_read", {"path": "a.txt"}, "")
    assert '"fs_read"' in claude["system"]
    assert claude["argv"][claude["argv"].index("--tools") + 1] == "WebSearch"  # and only that

    await ClaudeAdapter().complete("s", [
        ChatMessage("user", "read a.txt"),
        ChatMessage("assistant", tool_calls=[ToolCall("1", "fs_read", {"path": "a.txt"})]),
        ChatMessage("tool_result", "hello", tool_call_id="1"),
    ], [TOOL])
    assert "<tool_result>\nhello\n</tool_result>" in claude["prompt"]


async def test_an_answer_from_the_web_is_untrusted(claude: dict[str, Any]) -> None:
    claude["answer"]["modelUsage"] = {"haiku": {"webSearchRequests": 2}}
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "news?")], [TOOL])
    assert resp.untrusted


async def test_private_turns_and_spent_limits_go_to_the_local_model(
    claude: dict[str, Any],
) -> None:
    class Local:
        name, local = "ollama", True

        async def complete(self, *_: object) -> Any:
            from core.models.gateway import ModelResponse

            return ModelResponse("local", [])

    gateway = ModelGateway(ClaudeAdapter(), fallbacks=[Local()])
    ask = [ChatMessage("user", "my diagnosis")]
    assert (await gateway.complete("s", ask, [], RoutingMeta(tier=Tier.T0))).text == "local"
    assert "prompt" not in claude, "a private turn must never reach Claude"

    claude["answer"] = {"result": "You've hit your session limit", "is_error": True}
    with pytest.raises(ModelUnavailable) as failed:
        await ClaudeAdapter().complete("s", ask, [])
    assert failed.value.daily
    assert (await gateway.complete("s", ask, [])).text == "local"
