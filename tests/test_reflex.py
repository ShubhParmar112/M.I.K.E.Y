"""What M.I.K.E.Y does at once: understood whole, done, and never by a model's choice."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from core.config import Config
from core.events.schema import EventType, Provenance, Tier
from core.events.store import EventStore
from core.executor_client import ExecutorClient
from core.ingest.files import FileIngestor
from core.memory.store import MemoryStore
from core.models.gateway import ModelGateway
from core.orchestrator.brains import BRAINS
from core.orchestrator.loop import ApprovalRegistry, Orchestrator
from core.orchestrator.tools import TOOLS
from core.policy.engine import ACTION_RULES, Decision, PolicyEngine
from core.proactive.agenda import meetings
from core.proactive.discipline import Attention, may_speak
from core.proactive.nudge import NudgeStore
from core.reach import computer, files
from core.reflex.reflex import TOOL, Reflex
from core.reflex.when import Past, find, say
from core.storage.db import Database
from core.trace.store import TraceStore

WED = datetime(2027, 1, 6, 14, 0).astimezone()  # a Wednesday, 2 PM
APPS = {"Google Chrome": "chrome-id", "Visual Studio Code": "code-id", "File Explorer": "fx",
        "Uninstall Chrome": "bad", "Calculator": "calc", "PowerPoint": "ppt"}


@pytest.fixture
def events(tmp_path: Path) -> EventStore:
    return EventStore(Database(tmp_path / "m.db"))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Somebody's folders, oldest file first."""
    made = [
        "Downloads/ZoomInstaller.exe", "Downloads/Resume_old.pdf", "Documents/college/My Resume.docx",
        "Desktop/report.bat", "Desktop/DataScience Notes.pdf", "Documents/app/node_modules/budget.pdf",
        "Downloads/photo.crdownload", "Downloads/Resume/cover.txt",
    ]
    for age, name in enumerate(made):
        path = tmp_path / "home" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        os.utime(path, (1_000_000 + age, 1_000_000 + age))
    return tmp_path / "home"


@pytest.fixture
def reflex(events: EventStore, home: Path, monkeypatch: pytest.MonkeyPatch) -> Reflex:
    monkeypatch.delenv("MIKEY_PLACE", raising=False)
    return Reflex(
        Config(), events, apps=lambda: APPS, clock=lambda: WED,
        find_file=lambda wanted: files.find(wanted, home),
    )


# --- times -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected", "rest"),
    [
        ("to call mum at 5 tomorrow", "tomorrow at 5:00 PM", "to call mum"),
        ("to take pills at 8", "at 8:00 PM", "to take pills"),
        ("in an hour and a half to leave", "at 3:30 PM", "to leave"),
        ("in 2 hours and 15 minutes to go", "at 4:15 PM", "to go"),
        ("to submit on friday at 9:30 am", "on Friday at 9:30 AM", "to submit"),
        ("in 30 seconds to look up", "in 30 seconds", "to look up"),
        ("at noon to eat", "tomorrow at 12:00 PM", "to eat"),  # noon has gone
        ("at quarter to six to go", "at 5:45 PM", "to go"),
        ("tomorrow morning to pack", "tomorrow at 9:00 AM", "to pack"),
        ("to exercise for 20 minutes at 9", "at 9:00 PM", "to exercise for 20 minutes"),
        ("to buy 2 apples at five", "at 5:00 PM", "to buy 2 apples"),
        ("next wednesday to dance", "on 13 January at 9:00 AM", "to dance"),
    ],
)
def test_a_time_is_read_out_of_a_sentence(text: str, expected: str, rest: str) -> None:
    found = find(text, WED)
    assert found is not None
    assert (say(found[0], WED), found[1]) == (expected, rest)


def test_what_is_not_a_time_is_not_taken_for_one() -> None:
    assert find("to pay rent", WED) is None
    assert find("to meet them at 45", WED) is None
    with pytest.raises(Past):
        find("to eat today at 9 am", WED)


# --- what is heard -----------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "action"),
    [
        ("Hey Mikey, what's the time?", "time"), ("set volume to 30%", "volume"),
        ("unmute the sound", "unmute"), ("pause the music", "play_pause"),
        ("open chrome please", "open_app"), ("open vs code", "open_app"),
        ("open power point", "open_app"), ("open youtube", "open_site"),
        ("will it rain tomorrow", "weather"), ("what's on my calendar tomorrow", "agenda"),
        ("good morning mikey", "brief"), ("wake me up at 7", "timer"),
        ("set a 10 minute timer", "timer"), ("remind me to call mum at 5", "remind"),
        ("cancel all reminders", "cancel_reminder"),
    ],
)
def test_a_plain_request_is_recognised(reflex: Reflex, said: str, action: str) -> None:
    request = reflex.hear(said)
    assert request is not None and request.action == action
    assert request.args.get("name") != "Uninstall Chrome"


@pytest.mark.parametrize(
    "said",
    [
        "what is the time complexity of quicksort", "open the file", "open notes.txt",
        "good morning, can you summarise my notes", "search for my thesis notes",
        "remind me what we decided about the thesis", "what did I say about the weather",
        "start the thesis mission", "how are you", "what's the status of the migration", "",
    ],
)
def test_anything_more_goes_to_a_model(reflex: Reflex, said: str) -> None:
    assert reflex.hear(said) is None


def test_no_model_is_offered_any_of_it() -> None:
    assert TOOL not in {t["name"] for t in TOOLS}
    assert all(TOOL not in brain.tool_names for brain in BRAINS.values())


def test_every_request_has_a_rule_and_something_that_does_it() -> None:
    assert set(ACTION_RULES[TOOL].values()) == {Decision.ALLOW}
    for action in ACTION_RULES[TOOL]:
        assert callable(getattr(Reflex, f"_{action}")), action


@pytest.mark.parametrize(
    ("said", "action", "found"),
    [
        ("Alright, I want you to open a new tab in this browser and Search for GB", "web_search", "GB"),
        ("open chrome and search for cricket score", "web_search", "cricket score"),
        ("open a new tab", "open_site", "https://www.google.com"),
        ("open my gmail account", "open_site", "https://mail.google.com"),
        ("go to LinkedIn", "open_site", "https://www.linkedin.com"),
        # The website, though GitHub Desktop and Chrome both have the word in their names.
        ("open github", "open_site", "https://github.com"),
        ("open google", "open_site", "https://www.google.com"),
        ("open w3schools.com", "open_site", "https://w3schools.com"),
        ("open the NMIMS website", "web_search", "NMIMS"),
        ("open whatsapp", "open_app", "wa"),
        ("open github desktop", "open_app", "gh"),
        ("open my downloads folder", "open_file", "Downloads"),
        ("open my resume", "open_file", "My Resume.docx"),
        ("open the resume folder", "open_file", "Resume"),
        ("open the resume pdf", "open_file", "Resume_old.pdf"),
        ("open data science notes", "open_file", "DataScience Notes.pdf"),
        ("open the zoom installer from my downloads", "open_file", "ZoomInstaller.exe"),
        ("could you put the calculator up for me", "open_app", "calc"),
        ("show me my downloads", "open_file", "Downloads"),
        ("open the last file I downloaded", "open_file", "Resume_old.pdf"),
    ],
)
def test_apps_sites_and_files_open_by_name(
    reflex: Reflex, said: str, action: str, found: str
) -> None:
    APPS.update({"GitHub Desktop": "gh", "WhatsApp": "wa"})
    request = reflex.hear(said)
    assert request is not None and request.action == action
    value = next(request.args[k] for k in ("q", "url", "id", "path") if k in request.args)
    assert (Path(value).name if action == "open_file" else value) == found


def test_folders_are_walked_one_inside_the_other(
    reflex: Reflex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    year = home / "Documents/YEAR 4"
    for name in ("Semester VII/Optimaization Methods", "Semester VIII"):
        (year / name).mkdir(parents=True)
    # A newer one of the same name elsewhere is not the one on the screen.
    (home / "Desktop/Semester VII").mkdir(parents=True)
    went: list[Path] = []
    monkeypatch.setattr(files, "shown", None)
    monkeypatch.setattr(files.sys, "platform", "win32")
    monkeypatch.setattr(files, "_browse", lambda p: went.append(p) or True)

    assert reflex.hear("let's go into semester 7") is None  # nothing is open yet
    _ask(reflex, "open the year four folder")
    _ask(reflex, "go into semester 7 folder")
    _ask(reflex, "I wanted you to go into the optimization method")
    assert went == [year, year / "Semester VII", year / "Semester VII/Optimaization Methods"]
    assert reflex.hear("let's go into detail about sorting") is None
    monkeypatch.setattr(files, "shown", year)
    assert reflex.hear("go into semester 9") is None


def test_several_things_open_together_or_not_at_all(
    reflex: Reflex, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(computer, "launch", opened.append)
    monkeypatch.setattr("core.reflex.reflex.open_url", lambda url: opened.append(url) or files.OpenResult(True, ""))
    assert _ask(reflex, "open gmail, github and calculator") == "Opening gmail and github and Calculator, sir."
    assert opened == ["https://mail.google.com", "https://github.com", "calc"]
    assert reflex.hear("open gmail and write to my professor") is None


def test_a_program_runs_only_when_it_was_asked_for_as_one(
    reflex: Reflex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    shown: list[str] = []
    monkeypatch.setattr(files.sys, "platform", "win32")
    monkeypatch.setattr(files.os, "startfile", lambda p, cwd="": started.append(p), raising=False)
    monkeypatch.setattr(files, "show", lambda p: shown.append(p.name) or files.OpenResult(True, "x"))
    monkeypatch.setattr(files, "editor_command", lambda: None)

    assert reflex.hear("open zoom installer exe files please now") is None  # no such name
    assert reflex.hear("open zoominstaller") is None  # a program, and nothing said so
    _ask(reflex, "open report")  # a script: never run, whoever asks
    files.open_file(home / "Downloads/ZoomInstaller.exe", run=False)  # what a model gets
    assert started == [] and shown == ["report.bat", "ZoomInstaller.exe"]
    _ask(reflex, "run the zoom installer")
    assert [Path(p).name for p in started] == ["ZoomInstaller.exe"]


# --- what is done ------------------------------------------------------------


def _ask(reflex: Reflex, said: str) -> str:
    request = reflex.hear(said)
    assert request is not None, said
    return reflex.do(request).text


def test_volume_goes_down_to_nothing_and_then_up(
    reflex: Reflex, monkeypatch: pytest.MonkeyPatch
) -> None:
    pressed: list[tuple[int, int]] = []
    monkeypatch.setattr(computer, "press", lambda key, times=1: pressed.append((key, times)))
    assert _ask(reflex, "volume to 30") == "Volume at 30, sir."
    assert pressed == [(computer.VOLUME_DOWN, 50), (computer.VOLUME_UP, 15)]


def test_a_reminder_comes_once_survives_a_restart_and_says_if_it_is_late(
    reflex: Reflex, events: EventStore
) -> None:
    assert _ask(reflex, "remind me to call mum at 5") == (
        "I'll remind you at 5:00 PM, sir: call mum."
    )
    nudges = NudgeStore(events)
    restarted = Reflex(Config(), events, apps=dict, clock=lambda: WED).reminders
    five = WED.replace(hour=17)
    assert restarted.fire_due(nudges, five - timedelta(seconds=1)) == []
    [nudge] = restarted.fire_due(nudges, five + timedelta(hours=2))
    assert nudge.text == "Reminder, sir: call mum. That was for 5:00 PM."
    assert restarted.fire_due(nudges, five + timedelta(days=2)) == []

    at_3am = Attention(at=WED.replace(hour=3), said_this_session=99,
                       dismissals_by_kind={"reminder": 9})
    assert may_speak(nudge, at_3am).speak  # asked for, so never held back


def test_cancelling_asks_which_one_when_it_matters(reflex: Reflex) -> None:
    for said in ("remind me to call mum at 5", "remind me to pay rent at 6",
                 "set a timer for 5 minutes"):
        _ask(reflex, said)
    assert _ask(reflex, "cancel the reminder").startswith("Which one, sir?")
    assert _ask(reflex, "cancel the timer") == "Cancelled, sir."
    assert _ask(reflex, "cancel the reminder to pay rent") == "Cancelled, sir."
    assert _ask(reflex, "what are my reminders") == "call mum, at 5:00 PM."
    assert _ask(reflex, "cancel the reminder about dinner") == "I have nothing like that set, sir."


def test_a_reminder_with_no_time_asks_when(reflex: Reflex) -> None:
    assert _ask(reflex, "remind me to pay rent") == (
        "When, sir? For example: “remind me to pay rent at 5”."
    )
    assert reflex.reminders.pending() == []


# --- the calendar ------------------------------------------------------------


def _event(uid: str, start: str, title: str, *extra: str) -> str:
    return "\r\n".join(
        ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTART{start}", f"SUMMARY:{title}", *extra, "END:VEVENT"]
    )


@pytest.fixture
def calendar(events: EventStore, tmp_path: Path) -> EventStore:
    path = tmp_path / "cal.ics"
    path.write_text(
        "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                _event("a", ":20270106T163000", "Thesis review", "LOCATION:Room 402"),
                _event("b", ":20270104T093000", "Standup", "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,TH,FR",
                       "EXDATE:20270108T093000"),
                _event("b", ":20270107T110000", "Standup (moved)", "RECURRENCE-ID:20270107T093000"),
                _event("c", ":20270106T150000", "Cancelled thing", "STATUS:CANCELLED"),
                _event("d", ";VALUE=DATE:20270107", "Holiday"),
                _event("e", ":20270101T080000", "Daily, done", "RRULE:FREQ=DAILY;COUNT=3"),
                _event("f", ":20261226T120000", "Fortnightly", "RRULE:FREQ=WEEKLY;INTERVAL=2"),
                "END:VCALENDAR",
            ]
        ),
        encoding="utf-8", newline="",
    )
    FileIngestor(MemoryStore(events._db, events), "dev").ingest_path(path)
    return events


def test_a_week_of_calendar_is_worked_out(calendar: EventStore) -> None:
    start = WED.replace(hour=0)
    found = [(m.start.strftime("%a %H:%M"), m.title)
             for m in meetings(calendar, start, start + timedelta(days=7))]
    assert found == [
        ("Wed 09:30", "Standup"), ("Wed 16:30", "Thesis review"),
        ("Thu 00:00", "Holiday"), ("Thu 11:00", "Standup (moved)"),  # its 9:30 slot is empty
        ("Sat 12:00", "Fortnightly"),  # and Friday's standup was called off
        ("Mon 09:30", "Standup"),
    ]


def test_the_day_is_read_out_privately(reflex: Reflex, calendar: EventStore) -> None:
    _ask(reflex, "remind me to call mum at 5")
    request = reflex.hear("good morning")
    assert request is not None
    reply = reflex.do(request)
    assert reply.text == (
        "Good afternoon, sir. It's 2:00 PM on Wednesday, 6 January.\n"
        "In your calendar: 4:30 PM: Thesis review, Room 402.\n"
        "To remember: call mum, at 5:00 PM."
    )
    assert reply.private and reply.tainted


# --- the weather -------------------------------------------------------------


def test_the_weather_is_told_only_the_place(
    reflex: Reflex, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[httpx.URL] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        if "geocoding" in request.url.host:
            return httpx.Response(200, json={"results": [
                {"name": "Mumbai", "latitude": 19.07, "longitude": 72.88}]})
        return httpx.Response(200, json={
            "current": {"temperature_2m": 30.6, "weather_code": 0},
            "daily": {"weather_code": [0, 61], "temperature_2m_max": [33.2, 29.0],
                      "temperature_2m_min": [24.4, 23.0], "precipitation_probability_max": [0, 80]},
        })

    real = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw)
    )
    assert _ask(reflex, "what's the weather like in Mumbai today") == (
        "Mumbai: 31 degrees and clear, 24 to 33 today."
    )
    assert _ask(reflex, "will it rain in Mumbai tomorrow") == (
        "Mumbai tomorrow: raining, 23 to 29 degrees. Chance of rain 80 percent."
    )
    assert dict(asked[0].params) == {"name": "Mumbai", "count": "1"}
    assert _ask(reflex, "weather").startswith("Where, sir?")


# --- through a whole turn ----------------------------------------------------


async def test_a_turn_needs_no_model_and_is_still_on_the_record(
    tmp_path: Path, calendar: EventStore, reflex: Reflex
) -> None:
    class Never:
        name, local = "never", True

        async def complete(self, *_: object) -> None:
            raise AssertionError("a reflex must not call a model")

    db = calendar._db
    memory, traces, policy = MemoryStore(db, calendar), TraceStore(db), PolicyEngine(db)
    executor = ExecutorClient(tmp_path)
    orch = Orchestrator(
        Config(), memory, traces, policy, ModelGateway(Never()), executor, ApprovalRegistry(),
        reflex=reflex,
    )
    try:
        seen = [ev async for ev in orch.run_turn("s1", "what's on today?")]
    finally:
        await executor.close()
    final = seen[-1]
    assert [e.kind for e in seen] == ["status", "final"]
    assert "Thesis review" in final.data["text"]
    assert (final.data["tier"], final.data["tainted"]) == ("T0", True)
    said = calendar.recent(types=[EventType.ASSISTANT_MESSAGE.value])[-1]
    assert said.tier is Tier.T0 and said.provenance == Provenance(source="agent", trusted=False)
    audit = db.conn.execute("SELECT action, decision FROM audit").fetchall()
    assert [tuple(r) for r in audit] == [(TOOL, "allow")]
    assert traces.turn(final.data["turn_id"])[0]["kind"] == "reflex"
