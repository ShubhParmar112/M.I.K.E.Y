"""Claude through the login on this computer: no key, no hands of its own, never T0."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from core.cost.governor import price_for
from core.events.schema import Tier
from core.models import claude_adapter
from core.models.claude_adapter import ClaudeAdapter
from core.models.gateway import ChatMessage, ModelGateway, ModelUnavailable, RoutingMeta, ToolCall

TOOL = {"name": "fs_read", "description": "read a file", "input_schema": {"type": "object"}}


class _Process:
    """Stands in for `claude -p`: reads its question and says what it was told to."""

    def __init__(self, seen: dict[str, Any], argv: list[str], **kw: Any) -> None:
        self.seen, self.argv, self.ended = seen, argv, False
        self.env = kw["env"]
        self.system = Path(argv[argv.index("--system-prompt-file") + 1]).read_text("utf-8")
        self.stdin, self.stderr = io.BytesIO(), io.BytesIO(seen.get("stderr", b""))
        self.stdin.close = self._asked  # type: ignore[method-assign]
        self.stdout = iter(())
        seen["started"].append(self)

    def _asked(self) -> None:
        if self.seen.get("silent"):
            return
        content = json.loads(self.stdin.getvalue())["message"]["content"]
        self.seen.update(argv=self.argv, system=self.system, env=self.env, content=content, used=self,
                         prompt="".join(c.get("text", "") for c in content))
        lines = [*self.seen["before"], {"type": "result", **self.seen["answer"]}]
        self.stdout = iter([json.dumps(line).encode() for line in lines])

    def poll(self) -> int | None:
        return 0 if self.ended else None

    def kill(self) -> None:
        self.ended = True

    def wait(self) -> None: ...


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"answer": {"result": "Two, sir.", "is_error": False}, "before": [], "started": []}
    monkeypatch.setattr(claude_adapter.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(claude_adapter.subprocess, "Popen", lambda argv, **kw: _Process(seen, argv, **kw))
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
    assert claude["system"].startswith("Be dry.") and claude["prompt"] == "1+1?"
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
    claude["before"] = [{"type": "assistant", "message": {"id": "1", "content": [
        {"type": "text", "text": "Opening."},
        {"type": "tool_use", "name": "fs_read", "input": {"path": "a.txt"}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},  # not ours: dropped
    ]}}, {"type": "assistant", "message": {"id": "2", "content": [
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


async def test_a_call_with_a_bracket_out_of_place_is_done_and_not_read_aloud(claude: dict[str, Any]) -> None:
    claude["answer"]["result"] = '{"tool_calls": [{"name": "fs_read", "arguments": {"path": "a } b", "part": 2}]}}'
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "read it")], [TOOL])
    assert [(c.name, c.arguments) for c in resp.tool_calls] == [("fs_read", {"path": "a } b", "part": 2})]
    assert resp.text == ""


async def test_the_latest_picture_is_shown_to_it(claude: dict[str, Any]) -> None:
    await ClaudeAdapter().complete("s", [
        ChatMessage("user", "play"), ChatMessage("tool_result", "the board", picture=b"\x89PNG"),
    ], [TOOL])
    before, picture, after = claude["content"]
    assert picture["source"]["data"] == "iVBORw=="
    assert before["text"].endswith("<tool_result>\nthe board\n") and after["text"].startswith("\n</tool_result>")
    assert claude["argv"][claude["argv"].index("--max-turns") + 1] == "1"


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


async def test_one_is_ready_for_the_next_question_and_fits_any(claude: dict[str, Any]) -> None:
    """Starting one takes two seconds, so it is started before it is needed."""
    it = ClaudeAdapter()
    it.warm("You are Mikey.", [TOOL])
    it.warm("You are Mikey.", [TOOL])
    [ready] = claude["started"]
    await it.complete("You are Mikey.\n\nThey like tea.", [ChatMessage("user", "hello")], [TOOL])
    assert claude["used"] is ready and "tea" not in ready.system
    # What was new this turn came with the question, under a name no page can know.
    assert claude["prompt"] == f"<{it._mark}>\nThey like tea.\n</{it._mark}>\n\nhello"
    assert it._mark in ready.system
    # And another is started, for the next step. It is not used for a different brain.
    assert len(claude["started"]) == 2
    it.warm("You solve problems.", [])
    assert claude["started"][1] is not claude["started"][2]
    await it.complete("Something else entirely.", [ChatMessage("user", "hi")], [])
    assert claude["used"].system.startswith("Something else entirely.")


async def test_a_refused_native_call_is_not_waited_for(claude: dict[str, Any]) -> None:
    claude["before"] = [
        {"type": "assistant", "message": {"usage": {"output_tokens": 9}, "content": [
            {"type": "tool_use", "name": "fs_read", "input": {"path": "a.txt"}}]}},
        {"type": "user", "message": {"content": "no such tool"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "fs_read", "input": {"path": "late.txt"}}]}},
    ]
    resp = await ClaudeAdapter().complete("s", [ChatMessage("user", "read it")], [TOOL])
    assert [c.arguments for c in resp.tool_calls] == [{"path": "a.txt"}] and resp.usage["output_tokens"] == 9


async def test_one_that_dies_says_why(claude: dict[str, Any]) -> None:
    claude.update(silent=True, stderr=b"Please run /login")
    with pytest.raises(ModelUnavailable, match="/login"):
        await ClaudeAdapter().complete("s", [ChatMessage("user", "hi")], [])
