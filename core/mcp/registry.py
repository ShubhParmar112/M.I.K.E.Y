"""Which plugins exist, whether they are live, and what each may do.

A projection over the event log, exactly like `core/reach/projects.py` and for
the same reason: installing a plugin is a grant of authority, so what was
installed, when, how trusted it is and which of its actions were allowed all
have to be reconstructable.

**There is no tool for any of this.** The model can use the plugins it has been
given and cannot install, re-enable or widen one, so a document it reads cannot
talk it into reaching further. That is the same rule `mikey project add` follows.

**No secret ever enters this registry.** A plugin that needs an API key names
the *environment variable* it should receive; the value is read from the
environment at spawn time and never written down. The event log is exportable
and syncable, and a credential must be neither (ADR-001).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from core.events.schema import Event, EventType, Provenance
from core.events.store import EventStore
from core.policy.engine import Decision

#: A plugin whose output is believed no more than any other web page, but which
#: additionally may never reach ALLOW — see `Server.trust`.
UNTRUSTED = "untrusted"
DEFAULT_TRUST = "default"

_TYPES = [
    EventType.MCP_SERVER_ADDED.value,
    EventType.MCP_SERVER_REMOVED.value,
    EventType.MCP_SERVER_DISABLED.value,
    EventType.MCP_SERVER_ENABLED.value,
]
_SCAN = 10_000


@dataclass(frozen=True)
class Server:
    name: str
    #: argv, never a shell string: there is no shell in the spawn path, so a
    #: server name with a space or a semicolon in it is a filename, not syntax.
    command: tuple[str, ...]
    added: datetime
    enabled: bool = True
    #: "default" or "untrusted". Untrusted is a *ceiling*, not a label: no rule,
    #: and no claim the server makes about itself, can lift one of its actions to
    #: auto-allow (ADR-002 §4, E1 exit criterion 4).
    trust: str = DEFAULT_TRUST
    #: Names of environment variables to pass through. Names only.
    env_passthrough: tuple[str, ...] = ()
    cwd: str | None = None
    #: True when `collapse` had to shorten this server's schema to fit the
    #: budget. Surfaced by `mikey mcp tools` so truncation is visible, not silent.
    description: str = ""
    #: The Docker image it runs in. Empty means it runs as you, unconfined.
    image: str = ""
    network: bool = False
    #: Folders shared with the container: `PATH` (read-only) or `PATH:rw`.
    mounts: tuple[str, ...] = ()

    @property
    def is_untrusted(self) -> bool:
        return self.trust == UNTRUSTED


@dataclass(frozen=True)
class Rule:
    server: str
    action: str
    decision: Decision


@dataclass
class _Mutable:
    name: str
    command: tuple[str, ...]
    added: datetime
    enabled: bool = True
    trust: str = DEFAULT_TRUST
    env_passthrough: tuple[str, ...] = ()
    cwd: str | None = None
    description: str = ""
    image: str = ""
    network: bool = False
    mounts: tuple[str, ...] = ()
    rules: dict[str, Decision] = field(default_factory=dict)


class ServerRegistry:
    """The installed plugins, as a projection over the log."""

    def __init__(self, events: EventStore, device_id: str = "dev_desktop_1") -> None:
        self._events = events
        self._device = device_id

    # ---- the user's side (CLI only) ----

    def add(
        self,
        name: str,
        command: list[str],
        *,
        trust: str = DEFAULT_TRUST,
        env_passthrough: tuple[str, ...] = (),
        cwd: str | None = None,
        description: str = "",
        image: str = "",
        network: bool = False,
        mounts: tuple[str, ...] = (),
    ) -> Server:
        name = _clean_name(name)
        if not name:
            raise ValueError("a plugin needs a name")
        if not command:
            raise ValueError("a plugin needs a command to run")
        if trust not in (DEFAULT_TRUST, UNTRUSTED):
            raise ValueError(f"trust must be '{DEFAULT_TRUST}' or '{UNTRUSTED}'")
        if any("=" in var or not var.strip() for var in env_passthrough):
            # A caller passing KEY=value here would be writing a secret into the
            # log, which is the one thing this registry promises not to do.
            raise ValueError("env passthrough takes variable NAMES, not KEY=value pairs")
        self._events.append(
            Event(
                type=EventType.MCP_SERVER_ADDED.value,
                device=self._device,
                # "user", always: only the CLI appends this, and an audit reads
                # the provenance to see that it was not the model.
                provenance=Provenance(source="user", trusted=True),
                payload={
                    "name": name,
                    "command": list(command),
                    "trust": trust,
                    "env_passthrough": list(env_passthrough),
                    "cwd": cwd,
                    "description": description,
                    "image": image,
                    "network": network,
                    "mounts": list(mounts),
                },
            )
        )
        found = self.get(name)
        assert found is not None
        return found

    def remove(self, name: str) -> bool:
        name = _clean_name(name)
        if self.get(name) is None:
            return False
        self._append_simple(EventType.MCP_SERVER_REMOVED, name)
        return True

    def disable(self, name: str, reason: str = "") -> bool:
        """The kill switch (Gen 8's requirement, pulled forward with E1).

        Takes effect without a restart: the manager re-reads this projection
        every turn, so a disabled plugin is disconnected before the next one.
        """
        server = self.get(name)
        if server is None or not server.enabled:
            return False
        self._append_simple(EventType.MCP_SERVER_DISABLED, server.name, reason=reason)
        return True

    def enable(self, name: str) -> bool:
        server = self.get(name)
        if server is None or server.enabled:
            return False
        self._append_simple(EventType.MCP_SERVER_ENABLED, server.name)
        return True

    def set_rule(self, server: str, action: str, decision: Decision) -> Rule:
        """Author a per-action verdict.

        Only a human reaches this. A plugin's own manifest may *describe* an
        action as read-only, and that claim is advisory: third-party input cannot
        authorize anything, including its own privileges (02 §3, ADR-002 §4).
        """
        server = _clean_name(server)
        action = action.strip()
        if not action:
            raise ValueError("a rule needs an action")
        self._events.append(
            Event(
                type=EventType.MCP_RULE_SET.value,
                device=self._device,
                provenance=Provenance(source="user", trusted=True),
                payload={"server": server, "action": action, "decision": decision.value},
            )
        )
        return Rule(server, action, decision)

    # ---- reading ----

    def servers(self, *, include_disabled: bool = True) -> list[Server]:
        live = self._project()
        out = [
            Server(
                name=m.name,
                command=m.command,
                added=m.added,
                enabled=m.enabled,
                trust=m.trust,
                env_passthrough=m.env_passthrough,
                cwd=m.cwd,
                description=m.description,
                image=m.image,
                network=m.network,
                mounts=m.mounts,
            )
            for m in live.values()
        ]
        if not include_disabled:
            out = [s for s in out if s.enabled]
        return out

    def enabled(self) -> list[Server]:
        return self.servers(include_disabled=False)

    def get(self, name: str) -> Server | None:
        wanted = _clean_name(name)
        for server in self.servers():
            if server.name == wanted:
                return server
        return None

    def rules(self, server: str) -> dict[str, Decision]:
        """Per-action verdicts a human has authored for this plugin."""
        wanted = _clean_name(server)
        out: dict[str, Decision] = {}
        for ev in self._events.recent(types=[EventType.MCP_RULE_SET.value], limit=_SCAN):
            if _clean_name(str(ev.payload.get("server", ""))) != wanted:
                continue
            action = str(ev.payload.get("action", ""))
            try:
                out[action] = Decision(str(ev.payload.get("decision", "")))
            except ValueError:
                continue
        return out

    # ---- projection ----

    def _project(self) -> dict[str, _Mutable]:
        live: dict[str, _Mutable] = {}
        for ev in self._events.recent(types=_TYPES, limit=_SCAN):
            name = _clean_name(str(ev.payload.get("name", "")))
            if not name:
                continue
            if ev.type == EventType.MCP_SERVER_ADDED.value:
                command = ev.payload.get("command") or []
                if not isinstance(command, list) or not command:
                    continue
                env = ev.payload.get("env_passthrough") or []
                live[name] = _Mutable(
                    name=name,
                    command=tuple(str(c) for c in command),
                    added=ev.ts,
                    trust=str(ev.payload.get("trust") or DEFAULT_TRUST),
                    env_passthrough=tuple(str(e) for e in env if isinstance(env, list)),
                    cwd=(str(ev.payload["cwd"]) if ev.payload.get("cwd") else None),
                    description=str(ev.payload.get("description") or ""),
                    image=str(ev.payload.get("image") or ""),
                    network=bool(ev.payload.get("network")),
                    mounts=tuple(str(x) for x in ev.payload.get("mounts") or []),
                )
            elif ev.type == EventType.MCP_SERVER_REMOVED.value:
                live.pop(name, None)
            elif name in live:
                live[name].enabled = ev.type == EventType.MCP_SERVER_ENABLED.value
        return live

    def _append_simple(self, kind: EventType, name: str, **extra: object) -> None:
        self._events.append(
            Event(
                type=kind.value,
                device=self._device,
                provenance=Provenance(source="user", trusted=True),
                payload={"name": name, **extra},
            )
        )


def _clean_name(raw: str) -> str:
    """A plugin's handle.

    It becomes part of a tool name the model sees and part of a policy key, so
    it is restricted to characters that cannot forge structure in either — no
    colons, no underscores doubling as separators, no whitespace.
    """
    keep = [c.lower() for c in raw.strip() if c.isalnum() or c in "-."]
    return "".join(keep)[:32]
