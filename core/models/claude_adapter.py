"""Claude, through the Claude Code login already on this computer. No API key.

Runs `claude -p` once per model call. Claude gets no hands of its own: its file,
shell and plugin tools are switched off, and it asks for M.I.K.E.Y's tools in text,
so every action still goes through the policy engine and the approval cards. The one
exception is web search, which runs at Anthropic and marks the reply as untrusted.

This is a cloud model. Private (T0) turns never come here; see `ModelGateway`.

shortcut: a new process per call costs about two seconds; keep one open with
--input-format stream-json if that starts to matter.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from core.events.schema import ulid
from core.models.gateway import ChatMessage, ModelResponse, ModelUnavailable, ToolCall

TIMEOUT_S = 180.0
#: Removed so the login is what pays. With a key present Claude Code bills the key.
#: The rest would make it think it is running inside another Claude Code.
_HIDDEN = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")

_TOOLS = """

# Tools
To use tools, reply with ONLY this JSON, no other words and no code fence:
{"tool_calls": [{"name": "<tool>", "arguments": {...}}]}
You will be given the results, and can then use more tools or answer. Never claim to
have done something without calling the tool for it. You can also search the web
directly, without this JSON, for anything recent.

"""


def installed() -> bool:
    return shutil.which("claude") is not None


class ClaudeAdapter:
    name = "claude"
    local = False  # never eligible for Tier-0

    def __init__(self, model: str = "sonnet") -> None:
        self.model = model

    async def complete(
        self, system: str, messages: list[ChatMessage], tools: list[dict[str, Any]]
    ) -> ModelResponse:
        if tools:
            system += _TOOLS + "\n".join(
                json.dumps({k: t[k] for k in ("name", "description", "input_schema")})
                for t in tools
            )
        answer = await asyncio.to_thread(
            self._run, system, _transcript(messages), bool(tools),
            next((m.picture for m in reversed(messages) if m.picture), b""),
        )
        text = str(answer.get("result") or "")
        calls = _tool_calls(text) if tools else []
        # Sometimes it calls one of ours as a native tool, which Claude Code refuses
        # ("no such tool") and then reports the tool as unavailable. The call is
        # what it meant: take it, and drop the answer written after the refusal.
        offered = {t["name"] for t in tools}
        native = [ToolCall(ulid(), n, a) for n, a in answer.get("native_calls", []) if n in offered]
        if native and not calls:
            calls, text = native, ""
        usage = answer.get("usage") or {}
        searches = sum(
            int(m.get("webSearchRequests") or 0) for m in (answer.get("modelUsage") or {}).values()
        )
        return ModelResponse(
            text="" if calls else text,
            tool_calls=calls,
            usage={
                "input_tokens": sum(
                    int(usage.get(k) or 0)
                    for k in ("input_tokens", "cache_creation_input_tokens",
                              "cache_read_input_tokens")
                ),
                "output_tokens": int(usage.get("output_tokens") or 0),
            },
            notes=[f"searched the web ({searches})"] if searches else [],
            untrusted=searches > 0,
        )

    def _run(self, system: str, prompt: str, search: bool, picture: bytes = b"") -> dict[str, Any]:
        exe = shutil.which("claude")
        if exe is None:
            raise ModelUnavailable(self.name, "Claude Code is not installed")
        allowed = "WebSearch" if search else ""
        if picture:  # only this input format takes one
            prompt = json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/png",
                    "data": base64.b64encode(picture).decode(),
                }},
                {"type": "text", "text": prompt},
            ]}}) + "\n"
        # An empty folder: no project files or CLAUDE.md around it to pick up.
        with tempfile.TemporaryDirectory(prefix="mikey-claude-") as empty:
            # In a file because Windows cuts a command line off at 32k characters.
            prompt_file = Path(empty) / "system.txt"
            prompt_file.write_text(system, encoding="utf-8")
            try:
                done = subprocess.run(
                    [exe, "-p", "--safe-mode", "--model", self.model, "--effort", "low",
                     "--tools", allowed, *(["--allowedTools", allowed] if allowed else []),
                     "--strict-mcp-config", "--no-session-persistence",
                     *(["--input-format", "stream-json"] if picture else []),
                     "--output-format", "stream-json", "--verbose",
                     "--system-prompt-file", str(prompt_file)],
                    input=prompt.encode("utf-8"), capture_output=True, cwd=empty,
                    timeout=TIMEOUT_S,
                    env={k: v for k, v in os.environ.items() if k not in _HIDDEN},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                raise ModelUnavailable(self.name, "took too long to answer") from exc
            except OSError as exc:
                raise ModelUnavailable(self.name, f"could not start Claude Code ({exc})") from exc
        answer = _read_stream(done.stdout.decode("utf-8", "replace")) or {
            "is_error": True, "result": done.stderr.decode("utf-8", "replace")
        }
        if answer.get("is_error") or done.returncode:
            # Always a reason to fall back: offline, signed out and "limit reached"
            # are all things the local model survives.
            why = " ".join(str(answer.get("result") or "no reason given").split())[:200]
            raise ModelUnavailable(self.name, why, daily="limit" in why.lower())
        return answer


def _read_stream(out: str) -> dict[str, Any] | None:
    """The final result event, plus `native_calls`: the first native tool calls it
    tried, before Claude Code refused them. None when there is no result."""
    answer: dict[str, Any] | None = None
    native: list[tuple[str, dict[str, Any]]] = []
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            answer = ev
        elif ev.get("type") == "assistant" and not native:
            for block in (ev.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use" and block.get("name") != "WebSearch":
                    native.append((str(block.get("name")), dict(block.get("input") or {})))
    if answer is not None:
        answer["native_calls"] = native
    return answer


def _transcript(messages: list[ChatMessage]) -> str:
    """The conversation as one prompt, since each call starts from nothing."""
    if len(messages) == 1:
        return messages[0].text
    parts = []
    for m in messages:
        if m.role == "tool_result":
            parts.append(f"<tool_result>\n{m.text}\n</tool_result>")
        elif m.tool_calls:
            calls = [{"name": c.name, "arguments": c.arguments} for c in m.tool_calls]
            parts.append(f"<you>\n{m.text}{json.dumps({'tool_calls': calls})}\n</you>")
        else:
            who = "you" if m.role == "assistant" else "person"
            parts.append(f"<{who}>\n{m.text}\n</{who}>")
    return "\n".join(parts) + "\n\nContinue as yourself. Write only your next reply, untagged."


def _tool_calls(text: str) -> list[ToolCall]:
    """The calls in a reply that asks for tools. Empty for an ordinary answer."""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start = body.find('{"tool_calls"')
    if start < 0:
        return []
    try:
        asked = json.JSONDecoder().raw_decode(body[start:])[0]["tool_calls"]
        return [ToolCall(ulid(), str(c["name"]), dict(c.get("arguments") or {})) for c in asked]
    except (ValueError, KeyError, TypeError):
        return []
