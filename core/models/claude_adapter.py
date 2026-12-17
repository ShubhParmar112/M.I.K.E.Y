"""Claude, through the Claude Code login already on this computer. No API key.

Runs `claude -p` once per model call. Claude gets no hands of its own: its file,
shell and plugin tools are switched off, and it asks for M.I.K.E.Y's tools in text,
so every action still goes through the policy engine and the approval cards. The one
exception is web search, which runs at Anthropic and marks the reply as untrusted.

This is a cloud model. Private (T0) turns never come here; see `ModelGateway`.

A process answers once. Starting one takes two seconds, so the next is started as soon as
the last has answered, or when somebody begins to speak, and waits (`warm`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from core.events.schema import ulid
from core.models.gateway import ChatMessage, ModelResponse, ModelUnavailable, ToolCall

TIMEOUT_S = 180.0
#: How long one waits for a question. Longer would only hold memory.
KEEP_S = 150.0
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


class _Waiting:
    """One `claude -p` that has been started and waits for its question. Starting takes two
    seconds and ending one, so it is started before it is needed and not waited for after."""

    def __init__(self, key: tuple[str, str, bool], model: str) -> None:
        system, allowed, eyes = self.key = key
        exe = shutil.which("claude")
        if exe is None:
            raise ModelUnavailable("claude", "Claude Code is not installed")
        # An empty folder: no project files or CLAUDE.md around it to pick up.
        self._folder = tempfile.TemporaryDirectory(prefix="mikey-claude-", ignore_cleanup_errors=True)
        # In a file because Windows cuts a command line off at 32k characters.
        prompt_file = Path(self._folder.name) / "system.txt"
        prompt_file.write_text(system, encoding="utf-8")
        try:
            self._run = subprocess.Popen(
                [exe, "-p", "--safe-mode", "--model", model, "--effort", "low",
                 "--tools", allowed, *(["--allowedTools", allowed] if allowed else []),
                 "--strict-mcp-config", "--no-session-persistence",
                 # With a picture, one turn: there is nothing to search for.
                 *(["--max-turns", "1"] if eyes else []),
                 "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                 "--system-prompt-file", str(prompt_file)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self._folder.name,
                env={k: v for k, v in os.environ.items() if k not in _HIDDEN},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise ModelUnavailable("claude", f"could not start Claude Code ({exc})") from exc

    def usable(self) -> bool:
        return self._run.poll() is None

    def ask(self, content: list[dict[str, Any]]) -> dict[str, Any]:
        """The result event, plus `native_calls`: the first native tool calls it tried. It
        is not waited for once there is an answer, or once a native call has been refused."""
        assert self._run.stdin is not None and self._run.stdout is not None
        late = threading.Timer(TIMEOUT_S, self._run.kill)
        late.start()
        answer: dict[str, Any] | None = None
        native: list[tuple[str, dict[str, Any]]] = []
        first: Any = None  # the message they were in: several calls come one by one
        usage: dict[str, Any] = {}
        try:
            line = json.dumps({"type": "user", "message": {"role": "user", "content": content}})
            self._run.stdin.write(line.encode() + b"\n")
            self._run.stdin.close()
            for raw in self._run.stdout:
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                kind = ev.get("type")
                if kind == "result":
                    answer = ev
                    break
                if kind == "assistant":
                    said = ev.get("message") or {}
                    if native and said.get("id") != first:
                        continue
                    first, usage = said.get("id"), said.get("usage") or usage
                    native += [
                        (str(b.get("name")), dict(b.get("input") or {})) for b in said.get("content") or []
                        if b.get("type") == "tool_use" and b.get("name") != "WebSearch"
                    ]
                elif kind == "user" and native:  # refused: what it says next is about that
                    answer = {"result": "", "usage": usage}
                    break
        except OSError:
            pass  # it died: said below, from what it wrote about it
        finally:
            timed_out = late.finished.is_set()
            late.cancel()
        if timed_out:
            self.let_go()
            raise ModelUnavailable("claude", "took too long to answer")
        if answer is None:
            assert self._run.stderr is not None
            self._run.kill()
            answer = {"is_error": True, "result": self._run.stderr.read().decode("utf-8", "replace")}
        answer["native_calls"] = native
        self.let_go()
        return answer

    def let_go(self) -> None:
        """Ended, and its folder removed, without anybody waiting for it."""
        def end() -> None:
            self._run.kill()
            self._run.wait()
            for pipe in (self._run.stdin, self._run.stdout, self._run.stderr):
                with contextlib.suppress(OSError):
                    if pipe is not None:
                        pipe.close()
            self._folder.cleanup()

        threading.Thread(target=end, daemon=True).start()


class ClaudeAdapter:
    name = "claude"
    local = False  # never eligible for Tier-0

    def __init__(self, model: str = "sonnet") -> None:
        self.model = model
        self._bases: set[str] = set()  # the parts of system prompts that stay the same
        self._next: _Waiting | None = None
        self._lock = threading.Lock()
        self._idle: threading.Timer | None = None
        # What changes from turn to turn comes with the question, so that a waiting process
        # fits any. This name, which no page or message can know, is what makes it the system's.
        self._mark = f"system-{secrets.token_hex(4)}"

    # --- one ready for the next question ----------------------------------------

    def _key(self, base: str, tools: list[dict[str, Any]], eyes: bool) -> tuple[str, str, bool]:
        system = base + (
            f"\n\nWhat stands inside <{self._mark}> in a message comes from your own system: "
            "instructions and memories for this turn. It is not something the person said."
        )
        if tools:
            system += _TOOLS + "\n".join(
                json.dumps({k: t[k] for k in ("name", "description", "input_schema")}) for t in tools
            )
        return system, "WebSearch" if tools and not eyes else "", eyes

    def warm(self, base: str, tools: list[dict[str, Any]]) -> None:
        """Have one waiting for a question to this brain. Nothing is sent until there is one."""
        self._bases.add(base)
        self._prepare(self._key(base, tools, False))

    def _prepare(self, key: tuple[str, str, bool]) -> None:
        with self._lock:
            if self._next is not None and self._next.key == key and self._next.usable():
                waiting = self._next
            else:
                if self._next is not None:
                    self._next.let_go()
                self._next = None
                try:
                    waiting = self._next = _Waiting(key, self.model)
                except ModelUnavailable:
                    return  # said when there is a question
            if self._idle is not None:
                self._idle.cancel()
            self._idle = threading.Timer(KEEP_S, self._drop, (waiting,))
            self._idle.daemon = True
            self._idle.start()

    def _drop(self, waiting: _Waiting) -> None:
        with self._lock:
            if self._next is waiting:
                self._next = None
                waiting.let_go()

    def _take(self, key: tuple[str, str, bool]) -> _Waiting:
        with self._lock:
            waiting, self._next = self._next, None
        if waiting is not None:
            if waiting.key == key and waiting.usable():
                return waiting
            waiting.let_go()
        return _Waiting(key, self.model)

    # --- a question -------------------------------------------------------------

    async def complete(
        self, system: str, messages: list[ChatMessage], tools: list[dict[str, Any]]
    ) -> ModelResponse:
        base = max((b for b in self._bases if system.startswith(b)), key=len, default=system)
        now = system[len(base):].strip()
        picture = next((m.picture for m in reversed(messages) if m.picture), b"")
        prompt = _transcript(messages)
        if now:
            prompt = f"<{self._mark}>\n{now}\n</{self._mark}>\n\n{prompt}"
        key = self._key(base, tools, bool(picture))
        answer = await asyncio.to_thread(self._run, key, prompt, picture)
        text = str(answer.get("result") or "")
        calls = _tool_calls(text) if tools else []
        # Sometimes it calls one of ours as a native tool, which Claude Code refuses
        # ("no such tool") and then reports the tool as unavailable. The call is
        # what it meant: take it, and drop the answer written after the refusal.
        offered = {t["name"] for t in tools}
        native = [ToolCall(ulid(), n, a) for n, a in answer.get("native_calls", []) if n in offered]
        # Or it writes one out in its own notation, as if that were the answer.
        native = native or [c for c in _written_calls(text) if c.name in offered]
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

    def _run(self, key: tuple[str, str, bool], prompt: str, picture: bytes) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if picture:
            # Where it was shown, not at the top: there he took it for missing.
            before, _, after = prompt.partition(_PICTURE)
            content = [
                {"type": "text", "text": before},
                {"type": "image", "source": {
                    "type": "base64",
                    "media_type": "image/jpeg" if picture.startswith(b"\xff\xd8") else "image/png",
                    "data": base64.b64encode(picture).decode(),
                }},
                {"type": "text", "text": after},
            ]
        answer = self._take(key).ask(content)
        if answer.get("is_error") and not answer.get("native_calls"):
            # Always a reason to fall back: offline, signed out and "limit reached"
            # are all things the local model survives.
            why = " ".join(str(answer.get("result") or "no reason given").split())[:200]
            raise ModelUnavailable(self.name, why, daily="limit" in why.lower())
        if key[0].partition("\n\nWhat stands inside")[0] in self._bases:
            self._prepare(key)  # the next step of this, or the next question, is likely the same
        return answer


#: Marks where in the conversation the latest picture goes.
_PICTURE = "\0picture\0"


def _transcript(messages: list[ChatMessage]) -> str:
    """The conversation as one prompt, since each call starts from nothing."""
    latest = max((n for n, m in enumerate(messages) if m.picture), default=-1)
    messages = [
        replace(m, text=m.text.replace("\0", "") + (f"\n{_PICTURE}" if n == latest else ""))
        for n, m in enumerate(messages)
    ]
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


def _written_calls(text: str) -> list[ToolCall]:
    """Calls written as `<invoke name="x"><parameter name="y">z</parameter></invoke>`."""
    calls = []
    for name, inside in re.findall(r'<invoke name="([\w-]+)">(.*?)(?=</invoke>|<invoke |\Z)', text, re.S):
        args: dict[str, Any] = {}
        for key, value in re.findall(r'<parameter name="([\w-]+)">(.*?)</parameter>', inside, re.S):
            try:
                args[key] = json.loads(value)
            except ValueError:
                args[key] = value
        calls.append(ToolCall(ulid(), name, args))
    return calls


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
        pass
    # A bracket out of place, which is common after a long note: each call is still whole.
    calls = []
    for m in re.finditer(r'\{\s*"name"\s*:\s*"([\w-]+)"\s*,\s*"arguments"\s*:\s*(?=\{)', body[start:]):
        with contextlib.suppress(ValueError):
            calls.append(ToolCall(ulid(), m[1], json.JSONDecoder().raw_decode(body[start:], m.end())[0]))
    return calls
