"""The web client and what it relies on: device tokens, remote approvals, the page."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.config import Config
from core.events.schema import Event, EventType, now
from core.events.store import EventStore
from core.gateway.app import create_app
from core.gateway.auth import read_token, same_origin
from core.gateway.devices import DeviceRegistry
from core.memory.store import MemoryStore
from core.missions.store import MissionStep, MissionStore
from core.orchestrator.loop import ApprovalRegistry
from core.proactive.reminders import Reminders
from core.storage.db import Database

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    monkeypatch.setenv("MIKEY_VECTORS", "0")
    monkeypatch.setenv("MIKEY_PROACTIVE", "0")
    return Config()


@pytest.fixture
def client(config: Config):  # noqa: ANN201
    with TestClient(create_app(config)) as c:
        c.headers["Authorization"] = f"Bearer {read_token(config)}"
        yield c


def _elsewhere(config: Config) -> EventStore:
    """The log as another process sees it."""
    return EventStore(Database(config.db_path))


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- devices -----------------------------------------------------------------


def test_revoking_from_another_process_works_without_a_restart(config, client) -> None:  # noqa: ANN001
    devices = DeviceRegistry(_elsewhere(config))
    _, phone = devices.enrol("phone")
    _, tablet = devices.enrol("tablet")
    assert client.get("/v1/events", headers=_bearer(phone)).status_code == 200
    assert devices.revoke("phone") is True
    assert client.get("/v1/events", headers=_bearer(phone)).status_code == 401
    assert client.get("/v1/events", headers=_bearer(tablet)).status_code == 200


def test_pairing_a_name_again_retires_its_old_token(config) -> None:  # noqa: ANN001
    devices = DeviceRegistry(EventStore(Database(config.db_path)))
    _, lost = devices.enrol("phone")
    _, new = devices.enrol("phone")
    assert devices.match(lost) is None and devices.match(new) == "phone"


def test_the_log_never_holds_a_usable_token(config) -> None:  # noqa: ANN001
    events = EventStore(Database(config.db_path))
    _, token = DeviceRegistry(events).enrol("phone")
    assert all(token not in e.model_dump_json() for e in events.recent(limit=100))


def test_forgetting_a_revocation_cannot_undo_it(config, client) -> None:  # noqa: ANN001
    events = _elsewhere(config)
    devices = DeviceRegistry(events)
    _, token = devices.enrol("phone")
    devices.revoke("phone")
    revoked = events.recent(types=[EventType.DEVICE_REVOKED.value])[0]
    report = client.post("/v1/memory/forget", json={"event_id": revoked.id}).json()
    assert report["verified"] is False
    assert client.get("/v1/events", headers=_bearer(token)).status_code == 401


# --- the page ----------------------------------------------------------------


def test_the_page_is_public_and_its_data_is_not(config, client) -> None:  # noqa: ANN001
    with TestClient(create_app(config)) as stranger:
        page = stranger.get("/")
        assert page.status_code == 200 and "script-src 'self'" in page.headers[
            "content-security-policy"
        ]
        for asset in re.findall(r'(?:src|href)="(/app/[^"]+)"', page.text):
            assert stranger.get(asset).status_code == 200, asset
        assert stranger.get("/app/..%2f..%2fpyproject.toml").status_code == 404
        assert stranger.get("/favicon.ico").status_code == 404  # not an attack to report
        assert _elsewhere(config).recent(types=[EventType.AUTH_FAILURE.value]) == []
        assert stranger.get("/v1/approvals").status_code == 401


@pytest.mark.parametrize(
    ("origin", "host", "ok"),
    [
        ("http://100.64.0.7:43110", "100.64.0.7:43110", True),
        ("https://laptop.tail1.ts.net", "laptop.tail1.ts.net", True),
        ("http://evil.example:43110", "evil.example:43110", False),  # DNS rebinding
        ("http://100.64.0.7:43110", "100.64.0.9:43110", False),
        ("http://100.64.0.7:80", "100.64.0.7:43110", False),
        ("https://ts.net.evil.example", "ts.net.evil.example", False),
        ("null", "100.64.0.7:43110", False),
        (None, "100.64.0.7:43110", False),
    ],
)
def test_only_a_page_this_gateway_served_is_same_origin(origin, host, ok) -> None:  # noqa: ANN001
    assert same_origin(origin, host) is ok


def test_every_event_the_gateway_can_send_has_a_renderer() -> None:
    """A kind with no renderer is dropped in silence, and it could be the approval."""
    sent = {
        kind
        for path in ("core/orchestrator/loop.py", "core/missions/runner.py")
        for kind in re.findall(
            r'StreamEvent\(\s*"(\w+)"', (ROOT / path).read_text(encoding="utf-8")
        )
    }
    js = (ROOT / "apps/web/app.js").read_text(encoding="utf-8")
    table = js.split("const RENDER = {", 1)[1].split("\n};", 1)[0]
    assert len(sent) >= 6
    assert sent <= set(re.findall(r"^  (\w+)\(", table, re.M))


def test_the_page_never_builds_html_from_text() -> None:
    js = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "apps/web").glob("*.js"))
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", js)


# --- approvals from another surface ------------------------------------------


def test_a_card_is_listed_until_it_is_answered() -> None:
    async def go() -> None:
        registry = ApprovalRegistry()
        registry.create("a1", {"approval_id": "a1", "tool": "git"})
        assert [c["tool"] for c in registry.pending()] == ["git"]
        assert registry.resolve("a1", True, "once", "device:phone") is True
        assert registry.pending() == []
        assert registry.resolve("a1", False, "once", "cli") is False  # the second answer loses

    asyncio.run(go())


@pytest.mark.usefixtures("writes_ask")
async def test_a_mission_step_can_be_approved_from_the_phone(config) -> None:  # noqa: ANN001
    """The Gen 4 criterion in one process: started here, approved there, named in the audit."""
    import httpx

    app = create_app(config)
    events = _elsewhere(config)
    _, phone = DeviceRegistry(events).enrol("phone")
    mission = MissionStore(events).create(
        "write a note", [MissionStep("fs_write", {"path": "note.txt", "content": "hi"})]
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
        desktop = asyncio.create_task(
            http.post(
                f"/v1/missions/{mission.id}/run",
                headers=_bearer(str(read_token(config))), timeout=30,
            )
        )
        cards: list[dict] = []
        while not cards:
            assert not desktop.done(), desktop.result().text
            await asyncio.sleep(0.05)
            resp = await http.get("/v1/approvals", headers=_bearer(phone))
            cards = resp.json()["approvals"]
        again = await http.post(
            f"/v1/missions/{mission.id}/run", headers=_bearer(str(read_token(config)))
        )
        assert again.status_code == 409
        answered = await http.post(
            f"/v1/approvals/{cards[0]['approval_id']}",
            headers={**_bearer(phone), "x-mikey-client": "cli"},  # a lie the audit must ignore
            json={"approved": True},
        )
        assert answered.status_code == 200
        assert '"completed"' in (await desktop).text
    assert (config.workspace / "note.txt").read_text() == "hi"
    actors = [r["actor"] for r in Database(config.db_path).conn.execute("SELECT actor FROM audit")]
    assert "user:device:phone" in actors


# --- memory endpoints --------------------------------------------------------


def test_the_memory_endpoints_read_their_json_body(config, client, tmp_path) -> None:  # noqa: ANN001
    """All three answered 422 to every request: their models were out of FastAPI's sight."""
    note = tmp_path / "n.md"
    note.write_text("Asha Rao runs the Pune office with Dev Mehta.", encoding="utf-8")
    assert client.post("/v1/ingest", json={"path": str(note)}).json()["files_ingested"] == 1
    hit = client.post("/v1/memory/query", json={"q": "Pune office"}).json()["hits"][0]
    names = {r["entity"] for r in client.get("/v1/graph?entity=asha rao").json()["related"]}
    assert names == {"Pune", "Dev Mehta"}
    assert client.post("/v1/memory/forget", json={"event_id": hit["event_id"]}).json()["verified"]
    assert client.get("/v1/graph?entity=asha rao").status_code == 404


def test_a_database_from_before_the_graph_is_filled_on_open(config) -> None:  # noqa: ANN001
    db = Database(config.db_path)
    memory = MemoryStore(db, EventStore(db))
    memory.record(Event(type=EventType.MEMORY_NOTE.value, payload={"text": "Met Asha Rao at NMIMS."}))
    with db.conn as conn:
        conn.execute("DELETE FROM graph_mentions")
    assert MemoryStore(db, EventStore(db)).related("Asha Rao")["related"][0]["entity"] == "NMIMS"


def test_what_the_browser_hears_reaches_the_session_once(client) -> None:  # noqa: ANN001
    assert client.post("/v1/voice/words", json={"text": "hello"}).json() == {"ok": False}  # nobody there
    client.post("/v1/voice", json={"state": "listening"})
    client.get("/v1/voice?ears=busy")
    assert client.post("/v1/voice/words", json={"text": "open gmail"}).json() == {"ok": True}
    level = {"level": 0}
    assert client.post("/v1/voice/level", json=level).json()["ears"] == "busy"
    client.post("/v1/voice/words", json={"text": "please"})
    assert client.post("/v1/voice/level", json=level).json()["words"] == ["please"]
    assert client.post("/v1/voice/level", json=level).json()["words"] == []
    # A background tab that already knows the state is answered when it changes, or later.
    assert client.get("/v1/voice?ears=on&since=listening").json()["state"] == "listening"


def test_the_voice_screen_follows_a_turn_and_answers_back(config, client) -> None:  # noqa: ANN001
    def post(**body: object) -> None:
        assert client.post("/v1/voice", json=body).status_code == 200

    assert client.get("/v1/voice").json() == {"state": "off", "level": 0.0, "turns": []}
    post(state="listening")
    post(state="hearing")
    post(state="thinking", heard="what's new?")
    post(state="thinking", tool="web_search")
    post(state="speaking", said="One moment, sir.")
    post(state="thinking", ok=True)
    post(state="thinking", said="Plenty.", answer={"tainted": True})
    post(state="listening")
    post(state="speaking", said="Standing by.")  # nobody asked: not the answer above

    first, second = client.get("/v1/voice").json()["turns"]
    assert first == {
        "heard": "what's new?", "said": "Plenty.", "answer": {"tainted": True},
        "steps": [{"tool": "web_search", "ok": True}],
    }
    assert second["said"] == "Standing by."

    client.post("/v1/voice/press", json={"what": "stop"})
    reply = client.post("/v1/voice/level", json={"level": 0.4}).json()
    assert (reply["watched"], reply["press"]) == (True, "stop")
    assert client.post("/v1/voice/level", json={"level": 0}).json()["press"] is None  # once

    post(state="off")
    assert client.get("/v1/voice").json()["turns"] == []


def test_the_brief_says_what_is_coming_up(config, client) -> None:  # noqa: ANN001
    reminders = Reminders(_elsewhere(config))
    reminders.set("call home", now() + timedelta(hours=3))
    reminders.set("too far off", now() + timedelta(days=3))
    assert [n["text"] for n in client.get("/v1/brief").json()["next"]] == ["call home"]
