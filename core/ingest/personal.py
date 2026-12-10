"""Calendar and mail exports, read from files you saved yourself.

No account login: export an `.ics`, `.eml` or `.mbox` from the calendar or mail
app and ingest it. Each event or message becomes one item with a stable key, so a
newer export updates what changed instead of adding everything again.
"""

from __future__ import annotations

import email
import hashlib
import mailbox
import re
from collections.abc import Iterator
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import default as modern
from html.parser import HTMLParser
from pathlib import Path

CALENDAR = {".ics"}
MAIL = {".eml", ".mbox"}
MAX_BODY_CHARS = 20_000


@dataclass(frozen=True)
class Item:
    key: str
    text: str

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8", "replace")).hexdigest()


def read_items(path: Path) -> Iterator[Item | None]:
    """Every item in an export. None marks one that could not be read."""
    suffix = path.suffix.lower()
    if suffix in CALENDAR:
        yield from _calendar(path.read_text(encoding="utf-8-sig", errors="replace"))
    elif suffix == ".eml":
        yield _mail(path.read_bytes())
    else:
        box = mailbox.mbox(path, create=False)
        try:
            for key in box.iterkeys():
                yield _mail(box.get_bytes(key))
        finally:
            box.close()


# --- calendar ----------------------------------------------------------------

# NAME;PARAM="a:b":VALUE. A colon inside quotes does not end the name.
_LINE = re.compile(r'^([A-Za-z-]+)((?:;(?:"[^"]*"|[^":])*)?):(.*)$')
_STAMP = re.compile(r"^(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d)(\d\d)(Z?))?$")


def _when(params: str, value: str) -> str:
    m = _STAMP.match(value.strip())
    if not m:
        return value.strip()
    y, mo, d, hh, mm, _ss, z = m.groups()
    if hh is None:
        return f"{y}-{mo}-{d}"
    zone = re.search(r"TZID=\"?([^;:\"]+)", params, re.I)
    tail = " UTC" if z else f" {zone.group(1)}" if zone else ""
    return f"{y}-{mo}-{d} {hh}:{mm}{tail}"


def _unescape(value: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1] in "nN" else m[1], value).strip()


def _calendar(raw: str) -> Iterator[Item | None]:
    event: list[tuple[str, str, str]] | None = None
    nested = 0
    for line in re.sub(r"\r?\n[ \t]", "", raw).splitlines():
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            event, nested = [], 0
        elif event is None:
            continue
        elif upper == "END:VEVENT":
            yield _event(event)
            event = None
        elif upper.startswith("BEGIN:"):
            nested += 1  # a VALARM has its own DESCRIPTION, which is not the event's
        elif upper.startswith("END:"):
            nested -= 1
        elif not nested and (m := _LINE.match(line)):
            event.append((m[1].upper(), m[2], m[3]))
    if event is not None:
        yield None  # the file ends in the middle of an event


def _event(props: list[tuple[str, str, str]]) -> Item | None:
    first: dict[str, tuple[str, str]] = {}
    people: list[str] = []
    for name, params, value in props:
        first.setdefault(name, (params, value))
        if name in ("ATTENDEE", "ORGANIZER"):
            cn = re.search(r';CN=(?:"([^"]*)"|([^;:"]+))', params, re.I)
            who = (cn[1] or cn[2]) if cn else re.sub(r"(?i)^mailto:", "", value)
            if who not in people:
                people.append(who)
    if "DTSTART" not in first:
        return None

    def text(name: str) -> str:
        return _unescape(first[name][1]) if name in first else ""

    out = [
        f"Calendar event: {text('SUMMARY') or '(no title)'}",
        f"Starts: {_when(*first['DTSTART'])}",
    ]
    if "DTEND" in first:
        out.append(f"Ends: {_when(*first['DTEND'])}")
    for label, name in (("Where", "LOCATION"), ("Repeats", "RRULE"), ("Status", "STATUS")):
        if text(name):
            out.append(f"{label}: {text(name)}")
    skipped = [value for name, _, value in props if name == "EXDATE"]
    if skipped:
        out.append(f"Except: {','.join(skipped)}")
    if people:
        out.append(f"With: {', '.join(people)}")
    if text("DESCRIPTION"):
        out.append(text("DESCRIPTION")[:MAX_BODY_CHARS])
    body = "\n".join(out)
    uid = first.get("UID", ("", ""))[1].strip() or hashlib.sha256(body.encode()).hexdigest()
    # One moved occurrence of a weekly meeting shares the series' UID.
    return Item(f"calendar:{uid}:{first.get('RECURRENCE-ID', ('', ''))[1]}", body)


# --- mail --------------------------------------------------------------------


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag in ("script", "style"):
            self._hidden += 1
        elif tag in ("p", "br", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _mail(raw: bytes) -> Item | None:
    try:
        msg = email.message_from_bytes(raw, _class=EmailMessage, policy=modern)
        headers = [
            f"{label}: {str(msg[name]).strip()}"
            for label, name in (
                ("Email", "subject"), ("From", "from"), ("To", "to"), ("Date", "date"),
            )
            if msg[name]
        ]
        part = msg.get_body(preferencelist=("plain", "html"))
        body = str(part.get_content()) if part is not None else ""
        if part is not None and part.get_content_type() == "text/html":
            parser = _Text()
            parser.feed(body)
            body = "".join(parser.parts)
        key = str(msg["message-id"] or "").strip() or hashlib.sha256(raw).hexdigest()
    except Exception:  # noqa: BLE001 - one malformed message must not lose the mailbox
        return None
    if not headers:
        return None
    body = re.sub(r"\n\s*\n\s*", "\n\n", body).strip()[:MAX_BODY_CHARS]
    return Item(f"mail:{key}", "\n".join(headers) + "\n\n" + body)
