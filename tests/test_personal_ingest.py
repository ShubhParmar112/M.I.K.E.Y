"""Calendar and mail exports: updated, not duplicated; forgotten stays forgotten; private."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.events.store import EventStore
from core.ingest.files import FileIngestor
from core.memory.store import MemoryStore
from core.storage.db import Database

ICS = """BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
UID:standup\r
DTSTART;TZID=Asia/Kolkata:20270104T093000\r
RRULE:FREQ=WEEKLY\r
SUMMARY:Standup\\, weekly\r
ATTENDEE;CN="Rao: Asha";ROLE=REQ-PARTICIPANT:mailto:asha@example.com\r
DESCRIPTION:Bring the \r
 burndown chart\r
BEGIN:VALARM\r
DESCRIPTION:REMINDER-NOISE\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:standup\r
RECURRENCE-ID:20270111T093000\r
DTSTART:20270111T100000Z\r
SUMMARY:Standup moved\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:broken\r
SUMMARY:No start time\r
END:VEVENT\r
END:VCALENDAR\r
"""

MBOX = b"""From a@example.com Mon Jan  4 09:00:00 2027
Message-ID: <one@example.com>
From: Dev Mehta <dev@example.com>
To: you@example.com
Subject: =?utf-8?q?Caf=C3=A9_invoice?=
Content-Type: text/html; charset=utf-8

<html><style>p{color:red}</style><p>The <b>espresso</b> machine costs 900.</p></html>

From a@example.com Mon Jan  4 10:00:00 2027
From: Asha Rao <asha@example.com>
Subject: No message id

Lunch on Thursday?

"""


@pytest.fixture
def memory(db: Database) -> MemoryStore:
    return MemoryStore(db, EventStore(db))


def _texts(memory: MemoryStore) -> list[str]:
    return [e.payload["text"] for e in memory.events.recent(limit=100)]


def test_a_calendar_is_read_whole_and_kept_private(memory: MemoryStore, tmp_path: Path) -> None:
    path = tmp_path / "cal.ics"
    path.write_text(ICS, encoding="utf-8", newline="")
    report = FileIngestor(memory, "dev").ingest_path(path)
    assert report["chunks"] == 2 and report["skipped"] == ["1 unreadable in cal.ics"]

    weekly, moved = _texts(memory)  # the moved occurrence did not replace the series
    assert "Standup, weekly" in weekly and "2027-01-04 09:30 Asia/Kolkata" in weekly
    assert "With: Rao: Asha" in weekly and "Bring the burndown chart" in weekly
    assert "REMINDER-NOISE" not in weekly
    assert "2027-01-11 10:00 UTC" in moved

    hit = memory.recall("standup")[0]
    assert hit.private is True and hit.trusted is False


def test_a_newer_export_replaces_what_changed(memory: MemoryStore, tmp_path: Path) -> None:
    path = tmp_path / "cal.ics"
    path.write_text(ICS, encoding="utf-8", newline="")
    ingestor = FileIngestor(memory, "dev")
    ingestor.ingest_path(path)
    assert ingestor.ingest_path(path)["chunks"] == 0  # same export, nothing to do

    path.write_text(ICS.replace("T093000\r\nRRULE", "T113000\r\nRRULE"), encoding="utf-8", newline="")
    assert ingestor.ingest_path(path)["chunks"] == 1
    assert [t for t in _texts(memory) if "weekly" in t][0].count("11:30") == 1
    assert len(_texts(memory)) == 2


def test_an_import_that_was_cut_off_is_finished_next_time(
    memory: MemoryStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "long.eml"
    path.write_text("Subject: Long\n\n" + "A sentence about the garden. " * 400, encoding="utf-8")
    record, calls = memory.record, []

    def dies_on_the_second(event):  # noqa: ANN001, ANN202
        calls.append(event)
        if len(calls) == 2:
            raise OSError("power cut")
        return record(event)

    monkeypatch.setattr(memory, "record", dies_on_the_second)
    FileIngestor(memory, "dev").ingest_path(path)
    monkeypatch.undo()
    assert len(_texts(memory)) == 1
    written = FileIngestor(memory, "dev").ingest_path(path)["chunks"]
    assert written > 1 and len(_texts(memory)) == written


def test_mail_is_read_and_a_forgotten_message_stays_forgotten(
    memory: MemoryStore, tmp_path: Path
) -> None:
    path = tmp_path / "inbox.mbox"
    path.write_bytes(MBOX)
    ingestor = FileIngestor(memory, "dev")
    assert ingestor.ingest_path(path)["chunks"] == 2
    html = memory.recall("espresso")[0]
    assert "Email: Café invoice" in html.text and "The espresso machine costs 900." in html.text
    assert "color" not in html.text

    assert memory.forget(html.event_id)["verified"]
    assert ingestor.ingest_path(path)["chunks"] == 0
    assert memory.recall("espresso") == []
    assert ingestor.ingest_path(path, force=True)["chunks"] == 1  # unless you insist
