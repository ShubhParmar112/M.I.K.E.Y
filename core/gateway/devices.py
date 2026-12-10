"""One token per device, so losing a phone costs one token and not all of them.

A projection over the event log, like the plugin and project registries. Only the
token's SHA-256 is logged: the token is 32 random bytes, so there is nothing to
brute-force, and the log can be exported without carrying a credential.

Read from the log on every request. `mikey revoke` runs in another process, and a
revocation that waits for a restart is not one.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime

from core.events.schema import Event, EventType, Provenance
from core.events.store import EventStore
from core.gateway.auth import TOKEN_BYTES, client_label

_TYPES = [EventType.DEVICE_ENROLLED.value, EventType.DEVICE_REVOKED.value]
_SCAN = 10_000


@dataclass(frozen=True)
class Device:
    name: str
    token_hash: str
    enrolled: datetime


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class DeviceRegistry:
    def __init__(self, events: EventStore, device_id: str = "dev_desktop_1") -> None:
        self._events = events
        self._device = device_id

    def devices(self) -> list[Device]:
        live: dict[str, Device] = {}
        for ev in self._events.recent(types=_TYPES, limit=_SCAN):
            name = str(ev.payload["name"])
            live.pop(name, None)
            if ev.type == EventType.DEVICE_ENROLLED.value:
                live[name] = Device(name, str(ev.payload["token_hash"]), ev.ts)
        return list(live.values())

    def enrol(self, name: str) -> tuple[str, str]:
        """Mint a token for `name`; returns `(clean name, token)`.

        Enrolling a live name replaces its token, which is what replacing a lost
        phone needs: the old one stops working in the same step.
        """
        clean = client_label(name)
        if clean == "unknown":
            raise ValueError("a device needs a name made of letters, digits, '-', '_' or '.'")
        token = secrets.token_urlsafe(TOKEN_BYTES)
        self._append(EventType.DEVICE_ENROLLED, {"name": clean, "token_hash": _hash(token)})
        return clean, token

    def revoke(self, name: str) -> bool:
        if name not in {d.name for d in self.devices()}:
            return False
        self._append(EventType.DEVICE_REVOKED, {"name": name})
        return True

    def match(self, token: str | None) -> str | None:
        """The name of the live device holding `token`, or None."""
        if not token:
            return None
        presented = _hash(token)
        for d in self.devices():
            if secrets.compare_digest(presented, d.token_hash):
                return d.name
        return None

    def _append(self, kind: EventType, payload: dict[str, str]) -> None:
        self._events.append(
            Event(
                type=kind.value,
                device=self._device,
                provenance=Provenance(source="user", trusted=True),
                payload=payload,
            )
        )
