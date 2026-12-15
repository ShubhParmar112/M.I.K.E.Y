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
    seen: dict[str, Any] = {"answer": {"result": "Two, sir.", "is_error": False}, "before": []}

    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        system = Path(argv[argv.index("--system-prompt-file") + 1]).read_text("utf-8")
        seen.update(argv=argv, system=system, prompt=kw["input"].decode(), env=kw["env"])
        lines = [*seen["before"], {"type": "result", **seen["answer"]}]
        return subprocess.CompletedProcess(argv, 0, "\n".join(map(json.dumps, lines)).encode(), b"")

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


async def test_a_native_call_to_our_tool_is_taken_as_meant(claude: dict[str, Any]) -> None:
    """It called `open` natively, Claude Code refused, and it said the tool was missing."""
    claude["before"] = [{"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Opening."},
        {"type": "tool_use", "name": "fs_read", "input": {"path": "a.txt"}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},  # not ours: dropped
    ]}}, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "fs_read", "input": {"path": "retry.txt"}},
    ]}}]
    claude["answer"]["result"] = "The tool wasn't available, sir."
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "read a.txt")], [TOOL])
    assert [(c.name, c.arguments) for c in resp.tool_calls] == [("fs_read", {"path": "a.txt"})]
    assert resp.text == ""


async def test_a_native_call_that_used_up_the_turn_is_not_a_failure(claude: dict[str, Any]) -> None:
    claude["before"] = [{"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "fs_read", "input": {"path": "a.txt"}},
    ]}}]
    claude["answer"] = {"subtype": "error_max_turns", "is_error": True}
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "go", picture=b"\x89PNG")], [TOOL])
    assert [c.arguments for c in resp.tool_calls] == [{"path": "a.txt"}]


async def test_a_call_written_out_as_text_is_taken_as_meant(claude: dict[str, Any]) -> None:
    claude["answer"]["result"] = (
        'I\'ll read it.\n<invoke name="fs_read">\n<parameter name="path">a.txt</parameter>\n'
        '<parameter name="part">2</parameter>\n</invoke>\n<invoke name="Bash"><parameter name="x">ls</parameter></invoke>'
    )
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "read it")], [TOOL])
    assert [(c.name, c.arguments) for c in resp.tool_calls] == [("fs_read", {"path": "a.txt", "part": 2})]
    assert resp.text == ""


async def test_the_latest_picture_is_shown_to_it(claude: dict[str, Any]) -> None:
    await ClaudeAdapter().complete("s", [
        ChatMessage("user", "play"), ChatMessage("tool_result", "the board", picture=b"\x89PNG"),
    ], [TOOL])
    before, picture, after = json.loads(claude["prompt"])["message"]["content"]
    assert picture["source"]["data"] == "iVBORw=="
    assert before["text"].endswith("<tool_result>\nthe board\n") and after["text"].startswith("\n</tool_result>")
    assert claude["argv"][claude["argv"].index("--input-format") + 1] == "stream-json"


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
