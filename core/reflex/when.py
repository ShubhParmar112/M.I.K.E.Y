"""Reading a time out of ordinary speech, and saying one back.

    "call mum at 5 tomorrow"  ->  tomorrow 17:00, "call mum"

The person always hears the time that was understood, so a wrong reading is
caught when it is made and not when the reminder fails to come.

shortcut: English only, and one time per sentence; use a date library if
reminders need "every weekday" or dates like "the 3rd of March".
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
    "forty five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
}
_NUM = r"(?:\d+|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + ")"
_UNIT = {"sec": "seconds", "min": "minutes", "hou": "hours", "hr": "hours", "day": "days"}
_SPAN = re.compile(
    rf"\b(?P<lead>(?:in|for)\s+)?(?:about\s+)?(?:(?P<half>half an hour)|(?P<n>{_NUM})(?P<frac>\s+and a half)?[\s-]+"
    rf"(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)(?P<tail>\s+and a half)?"
    rf"(?:\s+(?:and\s+)?(?P<m>{_NUM})\s+(?:minutes?|mins?))?)(?P<hence>\s+from now)?\b",
    re.I,
)
_CLOCK = re.compile(
    rf"\b(?:(?:at|by|for|around)\s+)?(?:"
    rf"(?P<named>noon|midday|midnight)"
    rf"|(?P<rel>half past|quarter past|quarter to)\s+(?P<rh>{_NUM})"
    rf"|(?P<h>\d{{1,2}})(?:[:.](?P<min>\d\d))?\s*(?P<ap>[ap]\.?m\b\.?)"
    rf"|(?P<h2>\d{{1,2}}):(?P<min2>\d\d)"
    rf")(?:\s+o'?clock)?|\b(?:at|by)\s+(?P<h3>{_NUM})(?:\s+o'?clock)?\b(?!\s*(?:%|percent))",
    re.I,
)
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = re.compile(
    r"\b(?:(?:on|next|this)\s+)?(?P<day>today|tonight|tomorrow|" + "|".join(_DAYS) + r")\b"
    r"(?:\s+(?P<part>morning|afternoon|evening|night))?"
    r"|\b(?:this|in the)\s+(?P<part2>morning|afternoon|evening)\b",
    re.I,
)
_PART_HOUR = {"morning": 9, "afternoon": 15, "evening": 18, "night": 20}


class Past(ValueError):
    """A time that has already gone by."""


def _number(raw: str) -> int:
    return int(raw) if raw.isdigit() else _WORDS[raw.lower()]


def find(text: str, at: datetime, *, bare: bool = False) -> tuple[datetime, str] | None:
    """The moment named in `text`, and the text without it. None if there is none.

    `at` and the result are aware and local. `bare` is for timers, where "5 minutes"
    alone says when. In a reminder it is part of the task: "exercise for 5 minutes".
    """
    for m in _SPAN.finditer(text):
        if not (bare or m["hence"] or (m["lead"] or "").strip().lower() == "in"):
            continue
        if m["half"]:
            delta = timedelta(minutes=30)
        else:
            unit = next(v for k, v in _UNIT.items() if m["unit"].lower().startswith(k))
            size = _number(m["n"]) + (0.5 if m["frac"] or m["tail"] else 0)
            delta = timedelta(**{unit: size}) + timedelta(minutes=_number(m["m"]) if m["m"] else 0)
        return at + delta, _without(text, [m])

    clocks, days = list(_CLOCK.finditer(text)), list(_DAY.finditer(text))
    if not clocks and not days:
        return None
    clock, day = clocks[-1] if clocks else None, days[-1] if days else None
    rest = _without(text, [m for m in (clock, day) if m])

    name = (day["day"] or "today").lower() if day else ""
    part = ((day["part"] or day["part2"] or "") if day else "").lower()
    if name == "tonight":
        part = "night"
    date = at.date()
    if name == "tomorrow":
        date += timedelta(days=1)
    elif name in _DAYS:
        date += timedelta(days=(_DAYS.index(name) - at.weekday()) % 7 or 7)

    if clock is None:
        hours, minute = [_PART_HOUR.get(part, 9)], 0
    else:
        try:
            hours, minute = _clock(clock, part)
        except ValueError:
            return None  # "at 45" is not an hour
    options = [
        datetime(date.year, date.month, date.day, h, minute).astimezone() for h in hours
    ]
    ahead = [o for o in options if o > at]
    if not ahead:
        if name:
            raise Past
        ahead = [
            (o.replace(tzinfo=None) + timedelta(days=1)).astimezone() for o in options
        ]
    # "at 5" is five in the afternoon unless that would be the odd reading.
    return next((o for o in ahead if 7 <= o.hour < 23), ahead[0]), rest


def _clock(m: re.Match[str], part: str) -> tuple[list[int], int]:
    """The hours it could mean, and the minute."""
    if m["named"]:
        return [0 if m["named"].lower() == "midnight" else 12], 0
    if m["rel"]:
        hour, minute = _number(m["rh"]), {"half": 30, "quar": 15}[m["rel"][:4].lower()]
        if m["rel"].lower().endswith("to"):
            hour, minute = hour - 1 or 12, 45
    else:
        hour = _number(m["h"] or m["h2"] or m["h3"])
        minute = int(m["min"] or m["min2"] or 0)
    if hour > 23 or minute > 59:
        raise ValueError("not a time")
    half = (m["ap"] or "")[:1].lower() or {"morning": "a", "": ""}.get(part, "p")
    if half and hour <= 12:
        return [hour % 12 + (12 if half == "p" else 0)], minute
    return ([hour % 12, hour % 12 + 12] if 1 <= hour <= 12 else [hour]), minute


def _without(text: str, found: list[re.Match[str]]) -> str:
    for m in sorted(found, key=lambda m: m.start(), reverse=True):
        text = text[: m.start()] + " " + text[m.end() :]
    return re.sub(r"\s+", " ", text).strip(" ,.")


def clock(moment: datetime) -> str:
    """9:05 AM, with no leading zero on any platform."""
    return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def say(moment: datetime, at: datetime) -> str:
    """`moment` as a person would say it at `at`."""
    seconds = round((moment - at).total_seconds())
    if 0 < seconds < 60:
        return f"in {seconds} seconds"
    days = (moment.date() - at.date()).days
    if days == 0:
        return f"at {clock(moment)}"
    if days == 1:
        return f"tomorrow at {clock(moment)}"
    if 1 < days < 7:
        return f"on {moment:%A} at {clock(moment)}"
    return f"on {moment.day} {moment:%B} at {clock(moment)}"
