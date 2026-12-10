"""All connected plugins at once: what is resident, what it costs, and the one
door their results come through.

Three jobs, in order of how much they matter:

1. **Taint.** Every result from every plugin is marked untrusted, without
   exception and with no way to opt out. A plugin is third-party code reaching
   the network; its output is a web page as far as the policy engine is
   concerned. That one flag is the whole prompt-injection defence for E1,
   because `loop.py` already escalates auto-allows to ASK on a tainted turn and
   already prefixes the text with "data, not instructions".

2. **The budget.** Resident schemas are re-sent on every model call, so the
   total is held under a ceiling and printed by `mikey mcp tools` — a cost you
   can see before a turn spends it (ADR-002 §3).

3. **Isolation of failure.** A plugin that will not start, hangs, or dies
   mid-call degrades its own tool call and nothing else. No plugin failure may
   reach the turn, and none may take the gateway down.

Process isolation is `sandbox.py`: a plugin installed with an image runs in a
container. One installed with `--no-sandbox` runs as you, with your network.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from core.mcp.client import MCPError, RemoteTool, StdioClient
from core.mcp.collapse import (
    CHARS_PER_TOKEN,
    Collapsed,
    collapse,
    is_mcp_tool,
    native_chars,
    tool_name,
)
from core.mcp.registry import Server, ServerRegistry
from core.mcp.sandbox import docker_command
from core.policy.engine import Decision

log = logging.getLogger(__name__)

#: Least a server may be given, however many are registered. Below this the
#: enum itself would not fit and the plugin would be unusable rather than terse.
MIN_SERVER_CHARS = 220

#: Why a plugin connected fine and still is not available to the model. Phrased
#: as the remedy, because a person reading it in `mikey mcp list` wants to know
#: what to do rather than what arithmetic happened.
OVER_BUDGET = (
    "over the tool-schema budget — raise MIKEY_TOOL_SCHEMA_BUDGET or disable another plugin"
)


@dataclass
class _Live:
    server: Server
    client: StdioClient
    tools: list[RemoteTool]
    collapsed: Collapsed | None = None
    error: str = ""


@dataclass(frozen=True)
class CallOutcome:
    ok: bool
    output: str
    #: Always True. Named rather than assumed so a reader of this type can see
    #: that there is no path through this module that returns untainted output.
    tainted: bool = True


class MCPManager:
    """The connected plugins, kept in step with the registry.

    `sync()` is called at the start of every turn: it connects what has been
    added or re-enabled and disconnects what has been removed or disabled, which
    is what makes `mikey mcp disable` take effect without a restart.
    """

    def __init__(
        self,
        registry: ServerRegistry,
        *,
        token_budget: int = 4000,
        native_tools: list[dict[str, Any]] | None = None,
    ) -> None:
        self._registry = registry
        self._token_budget = max(0, token_budget)
        self._native_chars = native_chars(native_tools or [])
        self._live: dict[str, _Live] = {}

    # --- what the model sees -------------------------------------------------

    @property
    def budget_chars(self) -> int:
        return self._token_budget * CHARS_PER_TOKEN

    @property
    def mcp_budget_chars(self) -> int:
        """What is left for plugins once the native tools have been paid for."""
        return max(0, self.budget_chars - self._native_chars)

    def schemas(self) -> list[dict[str, Any]]:
        """Resident plugin schemas, for the operator brain's tool list."""
        return [live.collapsed.schema for live in self._live.values() if live.collapsed]

    def tool_names(self) -> frozenset[str]:
        return frozenset(
            live.collapsed.tool_name for live in self._live.values() if live.collapsed
        )

    def resident(self) -> list[Collapsed]:
        return [live.collapsed for live in self._live.values() if live.collapsed]

    def cost(self) -> dict[str, int]:
        mcp = sum(c.chars for c in self.resident())
        native_tokens = self._native_chars // CHARS_PER_TOKEN
        mcp_tokens = mcp // CHARS_PER_TOKEN
        return {
            "native_chars": self._native_chars,
            "native_tokens": native_tokens,
            "mcp_chars": mcp,
            "mcp_tokens": mcp_tokens,
            # The sum of the parts, not a separately rounded total: `mikey mcp
            # tools` prints "A native + B plugin = C", and a C that is not A + B
            # reads as a bug in the thing that is supposed to make the cost
            # legible.
            "total_tokens": native_tokens + mcp_tokens,
            "budget_tokens": self._token_budget,
        }

    def problems(self) -> dict[str, str]:
        """Servers that are registered and enabled but not usable, and why."""
        return {name: live.error for name, live in self._live.items() if live.error}

    # --- lifecycle -----------------------------------------------------------

    async def sync(self) -> None:
        """Bring connections in line with the registry. Never raises."""
        try:
            wanted = {s.name: s for s in self._registry.enabled()}
        except Exception as exc:  # noqa: BLE001 — a plugin registry must not break a turn
            log.warning("could not read the plugin registry: %s", exc)
            return

        for name in list(self._live):
            live = self._live[name]
            if name not in wanted or live.server != wanted[name] or _docker_was_off(live.error):
                # Removed, disabled, or respecified. A changed command, or changed
                # limits, is a different program, so the old one is not reused. A
                # plugin that failed only because Docker was not up yet tries again.
                await self._disconnect(name)

        for name, server in wanted.items():
            if name not in self._live:
                await self._connect(server)
            elif self._live[name].client.alive is False and not self._live[name].error:
                # It died since the last turn. Recorded, not silently retried
                # every turn: a crash loop would spawn a process per turn.
                self._live[name].error = "server exited"

        self._rebudget()

    async def close(self) -> None:
        for name in list(self._live):
            await self._disconnect(name)

    async def _connect(self, server: Server) -> None:
        command, stop = list(server.command), None
        if server.image:
            command, stop = docker_command(
                server.name, server.command, image=server.image, network=server.network,
                mounts=server.mounts, env=server.env_passthrough,
            )
        client = StdioClient(
            command,
            env_passthrough=server.env_passthrough,
            cwd=server.cwd,
            stop_command=stop,
        )
        entry = _Live(server=server, client=client, tools=[])
        self._live[server.name] = entry
        try:
            await client.start()
            entry.tools = await client.list_tools()
            if not entry.tools:
                entry.error = "server offers no tools"
        except MCPError as exc:
            entry.error = str(exc)
            await self._quietly_stop(client)
        except Exception as exc:  # noqa: BLE001 — a plugin must not break a turn
            entry.error = f"unexpected failure: {exc}"
            await self._quietly_stop(client)

    async def _disconnect(self, name: str) -> None:
        live = self._live.pop(name, None)
        if live is not None:
            await self._quietly_stop(live.client)

    @staticmethod
    async def _quietly_stop(client: StdioClient) -> None:
        try:
            await client.stop()
        except Exception as exc:  # noqa: BLE001
            log.debug("plugin did not stop cleanly: %s", exc)

    # --- the budget ----------------------------------------------------------

    def _rebudget(self) -> None:
        """Re-collapse every usable server to share the remaining budget.

        Done over the whole set rather than per server, because what one plugin
        may spend depends on how many others are resident — adding the twentieth
        has to shrink the other nineteen, not quietly blow the ceiling.

        Degradation alone cannot always get there. `NAMES` is the floor
        representation and it still costs something, so past some number of
        plugins the floors add up to more than the budget however terse each one
        is. When that happens the ceiling wins: the plugins that do not fit are
        left **not resident** and say so, rather than being served at a cost the
        person capped. Oldest first, so adding a twentieth plugin cannot silently
        evict the nineteen you already rely on.
        """
        for live in self._live.values():
            live.collapsed = None
            if live.error == OVER_BUDGET:
                live.error = ""  # recomputed below; the budget may have changed

        usable = sorted(
            (live for live in self._live.values() if live.tools and not live.error),
            key=lambda live: live.server.added,
        )
        remaining = self.mcp_budget_chars
        left = len(usable)
        for live in usable:
            share = max(MIN_SERVER_CHARS, remaining // left) if left else 0
            candidate = collapse(
                live.server.name,
                live.tools,
                char_budget=share,
                description=live.server.description,
            )
            left -= 1
            if candidate.chars > remaining:
                live.error = OVER_BUDGET
                continue
            live.collapsed = candidate
            remaining -= candidate.chars

    # --- dispatch ------------------------------------------------------------

    def owns(self, tool: str) -> bool:
        return is_mcp_tool(tool) and tool in self.tool_names()

    def server_for(self, tool: str) -> str | None:
        for live in self._live.values():
            if live.collapsed and live.collapsed.tool_name == tool:
                return live.server.name
        return None

    async def call(self, tool: str, arguments: dict[str, Any]) -> CallOutcome:
        """Run a plugin action. Never raises, and never returns untainted."""
        name = self.server_for(tool)
        if name is None:
            return CallOutcome(False, f"no such plugin tool: {tool}")
        live = self._live[name]
        action = str(arguments.get("action", "")).strip()
        if not action:
            return CallOutcome(False, f"{tool} needs an 'action' naming what to run")
        offered = live.collapsed.actions if live.collapsed else ()
        if action not in offered:
            # Refused here rather than forwarded: a model inventing an action
            # name should get a list of the real ones back, not a server-side
            # error whose wording is the plugin author's choice.
            return CallOutcome(
                False,
                f"'{action}' is not an action of the {name} plugin. "
                f"It offers: {', '.join(offered) or 'none'}",
            )
        args = arguments.get("args")
        if args is not None and not isinstance(args, dict):
            return CallOutcome(False, "'args' must be an object")
        try:
            ok, text = await live.client.call(action, args or {})
        except MCPError as exc:
            # The plugin broke, the turn did not. Recorded on the entry so
            # `mikey mcp list` can explain it afterwards.
            live.error = str(exc)
            return CallOutcome(False, f"plugin '{name}' failed: {exc}")
        except Exception as exc:  # noqa: BLE001 — nothing from a plugin reaches the turn
            live.error = f"unexpected failure: {exc}"
            return CallOutcome(False, f"plugin '{name}' failed unexpectedly: {exc}")
        return CallOutcome(ok, text)

    # --- what the policy engine asks ----------------------------------------
    #
    # Satisfies `core.policy.engine.McpPolicy`. The dependency points this way on
    # purpose: the policy engine defines what it needs to know and the plugin
    # layer answers, so policy never imports a plugin.

    def decision_for(self, server: str, action: str) -> Decision | None:
        try:
            return self._registry.rules(server).get(action)
        except Exception:  # noqa: BLE001
            return None

    def is_untrusted(self, server: str) -> bool:
        """Unknown servers count as untrusted.

        A tool call naming a server that is not registered should not be able to
        pick up the *more* permissive treatment by being unrecognisable.
        """
        try:
            found = self._registry.get(server)
        except Exception:  # noqa: BLE001
            return True
        return found is None or found.is_untrusted


def _docker_was_off(error: str) -> bool:
    """Docker Desktop starts well after login, and fails fast until then."""
    return "error during connect" in error or "Docker daemon" in error


def resolve_server(manager: MCPManager | None, tool: str) -> str:
    """The server name behind a model-facing tool name, for policy keys."""
    if manager is not None:
        found = manager.server_for(tool)
        if found is not None:
            return found
    from core.mcp.collapse import server_of

    return server_of(tool)


__all__ = [
    "CallOutcome",
    "MCPManager",
    "resolve_server",
    "tool_name",
]
