"""One MCP server's connection: spawn it, speak JSON-RPC, keep it from taking
the turn down with it.

**Hand-rolled rather than using the official SDK**, deliberately. E1 needs
exactly four operations (initialize, tools/list, tools/call, shut down) over one
transport, and it needs precise control of the thing that actually matters here:
a third-party subprocess must not be able to hang a turn, fill memory from
stderr, or raise an exception that escapes into the orchestrator. That is ~200
lines of understood code against a dependency whose failure modes would be
someone else's. ADR-001's "raw provider APIs only" reasoning applies.

Everything a server says is **untrusted data**. Its name, its tool
descriptions, its `instructions` field and its results are all written by code
the user installed but did not audit, so none of it may authorize anything —
`core/mcp/manager.py` marks every result tainted, and the policy engine's
existing taint rule does the rest.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
from collections import deque
from dataclasses import dataclass, field
from typing import Any

#: The revision of the protocol this client speaks.
PROTOCOL_VERSION = "2025-06-18"
#: How long any single request may take before the server is considered wedged.
REQUEST_TIMEOUT_S = 30.0
#: How long `initialize` may take. Higher than a normal request: a server's first
#: run often downloads itself (`npx` fetching a package).
STARTUP_TIMEOUT_S = 90.0
#: A single response line longer than this is refused rather than buffered. A
#: server that streams unbounded output must not be able to exhaust memory.
MAX_LINE_BYTES = 8 * 1024 * 1024
#: How much of a tool's output is kept. The orchestrator clamps again for the
#: model; this bound exists so a 500MB reply cannot be held in the first place.
MAX_RESULT_CHARS = 200_000
#: stderr lines retained for diagnostics. Bounded, and drained continuously —
#: an undrained stderr pipe fills and then blocks the child mid-write.
STDERR_LINES = 50


class MCPError(Exception):
    """Anything that went wrong talking to a server. Always caught at the
    manager boundary: a broken plugin degrades its own tool call and nothing
    else."""


@dataclass(frozen=True)
class RemoteTool:
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ServerInfo:
    name: str = ""
    version: str = ""
    #: Free text the server asks to have put in the model's prompt. Recorded,
    #: never used: it is the most direct injection channel a plugin has, and a
    #: server that could append to the system prompt would be able to ask for
    #: its own privileges (ADR-002 §4).
    instructions: str = ""


class StdioClient:
    """An MCP server running as a child process, spoken to over its stdio.

    One instance owns one subprocess. `start()` spawns and handshakes; every
    other call fails cleanly if the process is gone rather than hanging.
    """

    def __init__(
        self,
        command: list[str],
        *,
        env_passthrough: tuple[str, ...] = (),
        cwd: str | None = None,
        request_timeout_s: float = REQUEST_TIMEOUT_S,
        stop_command: list[str] | None = None,
    ) -> None:
        if not command:
            raise MCPError("a server needs a command to run")
        self._command = list(command)
        self._env_passthrough = env_passthrough
        self._cwd = cwd
        self._timeout = request_timeout_s
        #: Ending the `docker` client does not end the container it started.
        self._stop_command = stop_command
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._reader: asyncio.Task[None] | None = None
        self._draining: asyncio.Task[None] | None = None
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self._info = ServerInfo()
        #: Set the moment the transport is known to be finished (EOF, a failed
        #: read, or `stop()`), which is well before the process is reaped.
        self._closed = False

    # --- lifecycle -----------------------------------------------------------

    @property
    def alive(self) -> bool:
        """Whether this connection is still usable.

        `returncode` alone is not enough: it stays None until someone awaits the
        process, so a server that exited a second ago still reports as running.
        The reader sees the EOF immediately, so that is what is trusted — a stale
        "alive" would have the manager treat a dead plugin as healthy and send
        every later call down a write path that cannot work.
        """
        return self._proc is not None and self._proc.returncode is None and not self._closed

    @property
    def info(self) -> ServerInfo:
        return self._info

    @property
    def stderr_tail(self) -> list[str]:
        """The last few stderr lines, for `mikey mcp list` to explain a server
        that will not start. This is the only reason stderr is kept at all."""
        return list(self._stderr)

    def _env(self) -> dict[str, str]:
        """A deliberately narrow environment.

        Only variables the user named when registering the server are passed
        through, by name. The registry stores names and never values, so a
        credential a plugin needs lives in the environment (or a keychain) and
        not in the event log — which is exportable and syncable, and must never
        carry secrets (ADR-001).
        """
        base = {
            key: os.environ[key]
            for key in ("PATH", "PATHEXT", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")
            if key in os.environ
        }
        for key in self._env_passthrough:
            if key in os.environ:
                base[key] = os.environ[key]
        # So a server that shells out to `mikey` cannot recurse into this process.
        base["MIKEY_SANDBOXED"] = "1"
        return base

    async def start(self, timeout_s: float = STARTUP_TIMEOUT_S) -> ServerInfo:
        env = self._env()
        # Windows does not find `npx` by that name: it is `npx.cmd`, and only a
        # PATHEXT-aware lookup resolves it.
        program = shutil.which(self._command[0], path=env.get("PATH")) or self._command[0]
        try:
            self._proc = await asyncio.create_subprocess_exec(
                program,
                *self._command[1:],
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._cwd,
                env=env,
                # asyncio's default is 64 KiB, which one browser snapshot exceeds.
                limit=MAX_LINE_BYTES,
            )
        except (OSError, ValueError) as exc:
            raise MCPError(f"could not start {self._command[0]}: {exc}") from exc

        self._reader = asyncio.create_task(self._read_loop())
        self._draining = asyncio.create_task(self._drain_stderr())

        result = await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mikey", "version": "0.1.0"},
            },
            timeout_s=timeout_s,
        )
        server = result.get("serverInfo") or {}
        self._info = ServerInfo(
            name=str(server.get("name", "")),
            version=str(server.get("version", "")),
            instructions=str(result.get("instructions", ""))[:4000],
        )
        await self._notify("notifications/initialized", {})
        return self._info

    async def stop(self) -> None:
        """Terminate the server and release everything. Safe to call twice, and
        safe to call on a server that never started."""
        for task in (self._reader, self._draining):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._reader = self._draining = None
        proc = self._proc
        if proc is not None and proc.returncode is None:
            if os.name == "nt":
                await _kill_tree(proc.pid)
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                # A server that ignores SIGTERM is killed. Leaving it running
                # would leak a process per `mikey mcp disable`.
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
        if proc is not None and self._stop_command:
            await _run_quietly(*self._stop_command)
        self._fail_pending(MCPError("server stopped"))
        self._proc = None

    # --- operations ----------------------------------------------------------

    async def list_tools(self) -> list[RemoteTool]:
        """Every tool the server offers, paged through to the end."""
        tools: list[RemoteTool] = []
        cursor: str | None = None
        for _ in range(50):  # a bound, so a server cannot page forever
            params = {"cursor": cursor} if cursor else {}
            result = await self._request("tools/list", params)
            for raw in result.get("tools") or []:
                if not isinstance(raw, dict) or not raw.get("name"):
                    continue
                schema = raw.get("inputSchema")
                tools.append(
                    RemoteTool(
                        name=str(raw["name"]),
                        description=str(raw.get("description", "")),
                        input_schema=schema if isinstance(schema, dict) else {},
                    )
                )
            cursor = result.get("nextCursor") or None
            if cursor is None:
                break
        return tools

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        """Run one of the server's tools. Returns `(ok, text)`.

        A tool that reports failure is *not* an exception: a plugin saying "no
        such file" is a result the model should see and work with, exactly like
        an executor tool's `ok=False`.
        """
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        ok = not bool(result.get("isError"))
        return ok, _render_content(result.get("content"))

    # --- plumbing ------------------------------------------------------------

    async def _request(
        self, method: str, params: dict[str, Any], timeout_s: float | None = None
    ) -> dict[str, Any]:
        if not self.alive:
            raise MCPError(f"server is not running (last stderr: {'; '.join(self._stderr) or '-'})")
        self._next_id += 1
        request_id = self._next_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=timeout_s or self._timeout)
        except TimeoutError as exc:
            self._pending.pop(request_id, None)
            # A wedged server is not left attached: the next call would queue
            # behind the same stall, so the connection is dropped instead.
            raise MCPError(f"{method} timed out after {timeout_s or self._timeout:.0f}s") from exc

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def _write(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise MCPError("server has no stdin")
        line = json.dumps(message, ensure_ascii=False) + "\n"
        try:
            proc.stdin.write(line.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise MCPError(f"server closed its input: {exc}") from exc

    async def _read_loop(self) -> None:
        """Demultiplex responses by id.

        A single loop rather than a read per request, because a server may
        interleave notifications and log messages with the reply you are waiting
        for, and a naive "read the next line" would hand one request another's
        answer.
        """
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            while True:
                try:
                    raw = await proc.stdout.readline()
                except (asyncio.LimitOverrunError, ValueError) as exc:
                    self._fail_pending(MCPError(f"server sent an oversized message: {exc}"))
                    return
                if not raw:
                    self._closed = True  # EOF: the server exited
                    break
                if len(raw) > MAX_LINE_BYTES:
                    self._fail_pending(MCPError("server sent an oversized message"))
                    return
                try:
                    message = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue  # servers do print non-JSON noise to stdout
                if not isinstance(message, dict):
                    continue
                self._deliver(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the reader must never escape
            self._fail_pending(MCPError(f"connection failed: {exc}"))
            return
        # EOF with requests still waiting: the process died mid-call, and the
        # callers have to be told rather than left on a future nobody will set.
        self._fail_pending(
            MCPError(f"server exited (last stderr: {'; '.join(self._stderr) or '-'})")
        )

    def _deliver(self, message: dict[str, Any]) -> None:
        raw_id = message.get("id")
        if raw_id is None:
            return  # a notification: nothing waiting on it
        try:
            fut = self._pending.pop(int(raw_id))
        except (KeyError, TypeError, ValueError):
            return
        if fut.done():
            return
        error = message.get("error")
        if error is not None:
            detail = error.get("message") if isinstance(error, dict) else str(error)
            fut.set_exception(MCPError(f"server error: {detail}"))
            return
        result = message.get("result")
        fut.set_result(result if isinstance(result, dict) else {})

    def _fail_pending(self, exc: MCPError) -> None:
        # Reaching here means the transport is finished, whatever the process
        # table says yet, so the connection is marked dead before the waiters are
        # woken: a caller that retries on the exception must not be told the
        # server is still up.
        self._closed = True
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    async def _drain_stderr(self) -> None:
        """Keep reading stderr so the pipe cannot fill.

        An unread stderr pipe is a classic way for a chatty child to block
        forever mid-write, which would look exactly like a wedged server.
        """
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    return
                self._stderr.append(raw.decode("utf-8", errors="replace").rstrip()[:500])
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — diagnostics must not break the connection
            return


async def _kill_tree(pid: int) -> None:
    """End a Windows process and its descendants. `npx` is a .cmd wrapper, so
    terminating only the direct child would leave the plugin itself running."""
    await _run_quietly("taskkill", "/F", "/T", "/PID", str(pid))


async def _run_quietly(*command: str) -> None:
    with contextlib.suppress(OSError, TimeoutError):
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=10.0)


def _render_content(content: Any) -> str:
    """Flatten an MCP content array into text.

    Non-text parts are named rather than dropped: "an image came back" is
    information, and silently returning an empty string would read to the model
    as a tool that did nothing.
    """
    if isinstance(content, str):
        return content[:MAX_RESULT_CHARS]
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource":
            resource = item.get("resource")
            if isinstance(resource, dict) and "text" in resource:
                parts.append(str(resource["text"]))
            else:
                parts.append(f"[resource: {item.get('uri', 'unnamed')}]")
        else:
            parts.append(f"[{kind or 'unknown'} content, not shown]")
    return "\n".join(parts)[:MAX_RESULT_CHARS]
