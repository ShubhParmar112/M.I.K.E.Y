"""Event envelope — the source-of-truth record shape (architecture 02 §4).

Every fact in the system is an event; everything else is a projection.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

_ENCODING = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32


def ulid() -> str:
    """Lexicographically sortable, time-ordered id (ULID)."""
    ts = int(time.time() * 1000)
    out = ["0"] * 26
    for i in range(9, -1, -1):
        out[i] = _ENCODING[ts & 0x1F]
        ts >>= 5
    rand = int.from_bytes(os.urandom(10), "big")
    for i in range(25, 9, -1):
        out[i] = _ENCODING[rand & 0x1F]
        rand >>= 5
    return "".join(out)


def now() -> datetime:
    return datetime.now(UTC)


class Tier(StrEnum):
    T0 = "T0"  # never leaves device
    T1 = "T1"  # transient cloud inference allowed
    T2 = "T2"  # public


class EventType(StrEnum):
    USER_MESSAGE = "conversation.message.user"
    ASSISTANT_MESSAGE = "conversation.message.assistant"
    ACTION_EXECUTED = "action.executed"
    INGEST_DOCUMENT = "ingest.document"
    MEMORY_NOTE = "memory.note"  # a durable fact M.I.K.E.Y was asked to remember (semantic tier)
    MEMORY_EPISODE = "memory.episode"  # a summary of what happened in a session (episodic tier)
    MISSION_CREATED = "mission.created"  # a durable multi-step plan
    MISSION_STEP_RESULT = "mission.step.result"  # one step's outcome (durable progress)
    MODEL_USAGE = "model.usage"  # one model call's tokens + cost (the spend ledger)
    NUDGE_RAISED = "proactive.nudge.raised"  # something M.I.K.E.Y wants to say first
    NUDGE_DELIVERED = "proactive.nudge.delivered"  # ...and when it got said, or was dropped
    REMINDER_SET = "reminder.set"  # something to be told at a given time
    REMINDER_CLOSED = "reminder.closed"  # ...said, or cancelled
    PROJECT_REGISTERED = "reach.project.registered"  # a directory the user opened up
    PROJECT_FORGOTTEN = "reach.project.forgotten"  # ...and closed again
    # Gateway access (E0). The gateway stopped being unreachable-by-default when it
    # learned to bind to the network, so who knocks is now worth recording: a
    # rejected request is the first and often only sign of something on the network
    # trying the door.
    AUTH_FAILURE = "gateway.auth.failure"
    AUTH_TOKEN_CREATED = "gateway.auth.token.created"  # a bearer token was minted
    DEVICE_ENROLLED = "gateway.device.enrolled"  # a phone got its own token
    DEVICE_REVOKED = "gateway.device.revoked"  # ...and lost it again
    # MCP plugins (E1). Installing one is a human act with real consequence — it is
    # third-party code running as you — so the install, the kill switch and every
    # per-action rule are events, reconstructable like everything else.
    MCP_SERVER_ADDED = "mcp.server.added"
    MCP_SERVER_REMOVED = "mcp.server.removed"
    MCP_SERVER_DISABLED = "mcp.server.disabled"  # the kill switch
    MCP_SERVER_ENABLED = "mcp.server.enabled"
    MCP_RULE_SET = "mcp.rule.set"  # a human granting or withdrawing an action


class Provenance(BaseModel):
    source: str = "user"  # "user" | "agent" | "connector:<name>" | "web:<url>"
    trusted: bool = True


class Event(BaseModel):
    id: str = Field(default_factory=ulid)
    v: int = 1
    type: str
    ts: datetime = Field(default_factory=now)
    device: str = "dev_desktop_1"
    tier: Tier = Tier.T1
    provenance: Provenance = Field(default_factory=Provenance)
    payload: dict[str, Any] = Field(default_factory=dict)
