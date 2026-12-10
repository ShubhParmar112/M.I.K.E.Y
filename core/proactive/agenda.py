"""What is in the calendar, worked out from the `.ics` exports already in memory.

shortcut: of repeating events, daily and weekly ones are followed and monthly or
yearly ones are not; use dateutil's rrule when somebody misses one.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from core.events.schema import EventType
from core.events.store import EventStore

_STARTS = re.compile(r"^Starts: (\d{4}-\d\d-\d\d)(?: (\d\d:\d\d))?(?: (.+))?$", re.M)
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


@dataclass(frozen=True)
class Meeting:
    title: str
    start: datetime  # aware, local
    all_day: bool = False
    where: str = ""
    #: Set when the calendar named a time zone this computer does not know. The hour
    #: is then the one written in the calendar, and saying the zone keeps it honest.
    zone: str = ""


def _line(text: str, label: str) -> str:
    m = re.search(rf"^{label}: (.+)$", text, re.M)
    return m[1].strip() if m else ""


def has_calendar(events: EventStore) -> bool:
    return any(True for _ in _documents(events))


def _documents(events: EventStore) -> Iterator[tuple[str, str]]:
    for ev in events.recent(types=[EventType.INGEST_DOCUMENT.value], limit=1_000_000):
        item = str(ev.payload.get("item") or "")
        if item.startswith("calendar:") and ev.payload.get("chunk") == 0:
            yield item, str(ev.payload["text"])


def meetings(events: EventStore, start: datetime, end: datetime) -> list[Meeting]:
    """Everything starting in [start, end), soonest first."""
    documents = list(_documents(events))
    # A moved occurrence is its own item, keyed by the slot it left empty.
    moved: dict[str, set[str]] = {}
    for item, _ in documents:
        series, _, slot = item.rpartition(":")
        if slot:
            moved.setdefault(series, set()).add(slot[:8])

    found = []
    for item, text in documents:
        m = _STARTS.search(text)
        if not m or _line(text, "Status").upper() == "CANCELLED":
            continue
        day, clock, zone = m.groups()
        first = datetime.fromisoformat(f"{day} {clock or '00:00'}")
        tz, unknown = _zone(zone)
        series, _, slot = item.rpartition(":")
        skip = set() if slot else set(moved.get(series, ()))
        skip |= {s[:8] for s in _line(text, "Except").split(",") if s}
        for when in _occurrences(first, _line(text, "Repeats"), end):
            if when.strftime("%Y%m%d") in skip:
                continue
            moment = (when.replace(tzinfo=tz) if tz else when).astimezone()
            if start <= moment < end:
                found.append(
                    Meeting(
                        _line(text, "Calendar event") or "(no title)", moment,
                        clock is None, _line(text, "Where"), unknown,
                    )
                )
    return sorted(found, key=lambda x: x.start)


def _zone(name: str | None) -> tuple[tzinfo | None, str]:
    if not name:
        return None, ""
    if name == "UTC":
        return UTC, ""
    try:
        return ZoneInfo(name), ""
    except (LookupError, ValueError, OSError):
        return None, name


def _occurrences(first: datetime, rule: str, end: datetime) -> Iterator[datetime]:
    """Naive starts, in the event's own zone, up to `end`."""
    parts = dict(p.split("=", 1) for p in rule.upper().split(";") if "=" in p)
    freq = parts.get("FREQ")
    if freq not in ("DAILY", "WEEKLY"):
        yield first
        return
    every = max(1, int(parts.get("INTERVAL") or 1))
    count = int(parts.get("COUNT") or 0)
    until = parts.get("UNTIL", "")[:8]
    days = [_WEEKDAYS.index(d) for d in parts.get("BYDAY", "").split(",") if d in _WEEKDAYS]
    week = first.date() - timedelta(days=first.weekday())
    last = end.replace(tzinfo=None) + timedelta(days=1)  # a day's slack for time zones
    when, seen = first, 0
    while when <= last and (not until or when.strftime("%Y%m%d") <= until):
        if freq == "DAILY":
            due = (when - first).days % every == 0 and (not days or when.weekday() in days)
        else:
            due = (when.date() - week).days // 7 % every == 0 and (
                when.weekday() in (days or [first.weekday()])
            )
        if due:
            seen += 1
            if count and seen > count:
                return
            yield when
        when += timedelta(days=1)
