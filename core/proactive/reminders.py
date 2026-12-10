"""Reminders and timers: a projection over the log, so they survive a restart.

When one is due it becomes a nudge, and every surface already knows how to say
those. One that came due while the computer was off is said late, and says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from core.events.schema import Event, EventType, Provenance, Tier, now, ulid
from core.events.store import EventStore
from core.proactive.nudge import Nudge, NudgeStore, Urgency, new_nudge
from core.reflex.when import say

_TYPES = [EventType.REMINDER_SET.value, EventType.REMINDER_CLOSED.value]
_SCAN = 10_000
LATE = timedelta(minutes=2)


@dataclass(frozen=True)
class Reminder:
    id: str
    text: str  # empty for a plain timer
    due: datetime


class Reminders:
    def __init__(self, events: EventStore, device_id: str = "dev_desktop_1") -> None:
        self._events = events
        self._device = device_id

    def set(self, text: str, due: datetime) -> Reminder:
        reminder = Reminder(ulid(), text, due)
        self._append(
            EventType.REMINDER_SET,
            {"reminder_id": reminder.id, "text": text, "due": due.isoformat()},
        )
        return reminder

    def close(self, reminder_id: str, how: str) -> None:
        self._append(EventType.REMINDER_CLOSED, {"reminder_id": reminder_id, "how": how})

    def pending(self) -> list[Reminder]:
        """Still to come, soonest first."""
        live: dict[str, Reminder] = {}
        for ev in self._events.recent(types=_TYPES, limit=_SCAN):
            key = str(ev.payload["reminder_id"])
            if ev.type == EventType.REMINDER_CLOSED.value:
                live.pop(key, None)
            else:
                live[key] = Reminder(
                    key, str(ev.payload["text"]),
                    datetime.fromisoformat(ev.payload["due"]).astimezone(),
                )
        return sorted(live.values(), key=lambda r: r.due)

    def fire_due(self, nudges: NudgeStore, at: datetime | None = None) -> list[Nudge]:
        """Turn every reminder that is due into a nudge."""
        at = (at or now()).astimezone()
        fired = []
        for r in self.pending():
            if r.due > at:
                break
            text = f"Reminder, sir: {r.text}." if r.text else "Your timer is done, sir."
            if at - r.due > LATE:
                text += f" That was for {say(r.due, at).removeprefix('at ')}."
            nudge = new_nudge(
                "reminder", text, urgency=Urgency.HIGH, dedup_key=f"reminder:{r.id}"
            )
            if nudges.raise_nudge(nudge) is not None:
                fired.append(nudge)
            # Closed second: a crash in between says it twice at worst, never not at all.
            self.close(r.id, "fired")
        return fired

    def _append(self, kind: EventType, payload: dict[str, str]) -> None:
        self._events.append(
            Event(
                type=kind.value, device=self._device, tier=Tier.T0,
                provenance=Provenance(source="user", trusted=True), payload=payload,
            )
        )
