"""Opening apps on the phone the person is talking from."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.config import Config
from core.events.schema import ulid
from core.events.store import EventStore
from core.executor_client import ExecutorClient
from core.memory.store import MemoryStore
from core.models.fake_adapter import FakeAdapter
from core.models.gateway import ModelGateway, ModelResponse, ToolCall
from core.orchestrator.loop import ApprovalRegistry, Orchestrator
from core.policy.engine import PolicyEngine
from core.reach.phone import phone_link
from core.reflex.reflex import Reflex
from core.storage.db import Database
from core.trace.store import TraceStore


@pytest.mark.parametrize(
    ("target", "url"),
    [
        ("Google Photos", "googlephotos://"),
        ("the WhatsApp app", "whatsapp://"),
        ("whatsapp://send?text=hello", "whatsapp://send?text=hello"),
        ("shortcuts://run-shortcut?name=Alarm", "shortcuts://run-shortcut?name=Alarm"),
        ("tel:+911234567890", "tel:+911234567890"),
        ("gmail.com", "https://gmail.com"),
    ],
)
def test_names_and_links_become_phone_links(target: str, url: str) -> None:
    assert phone_link(target)[1] == url  # type: ignore[index]


@pytest.mark.parametrize("target", ["javascript:alert(1)", "file:///etc/passwd", "data:text/html,x", "some app nobody has"])
def test_script_files_and_unknown_apps_are_refused(target: str) -> None:
    assert phone_link(target) is None


def _orch(tmp_path: Path, script: list[ModelResponse], reflex: bool = False) -> tuple[Orchestrator, FakeAdapter]:
    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    events = EventStore(db)
    model = FakeAdapter(script)
    orch = Orchestrator(
        config, MemoryStore(db, events), TraceStore(db), PolicyEngine(db),
        ModelGateway(model), ExecutorClient(config.workspace), ApprovalRegistry(),
        reflex=Reflex(config, events, apps=lambda: {}) if reflex else None,
    )
    return orch, model


def _open(target: str, **extra: Any) -> list[ModelResponse]:
    return [
        ModelResponse(text="", tool_calls=[ToolCall(id=ulid(), name="open", arguments={"target": target, **extra})]),
        ModelResponse(text="Done, sir.", tool_calls=[]),
    ]


async def _run(orch: Orchestrator, said: str, surface: str = "") -> list[Any]:
    return [ev async for ev in orch.run_turn("s", said, surface=surface)]


async def test_from_the_phone_open_acts_on_the_phone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    orch, model = _orch(tmp_path, _open("google photos"), reflex=True)
    seen = await _run(orch, "open google photos", surface="phone")
    opened = [ev.data for ev in seen if ev.kind == "phone_open"]
    assert opened == [{"name": "google photos", "url": "googlephotos://"}]
    assert "talking to you from their iPhone" in model.systems[0]  # the model knows where they are
    assert next(ev for ev in seen if ev.kind == "action_result").data["ok"] is True


async def test_from_the_computer_the_phone_is_out_of_reach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    orch, model = _orch(tmp_path, _open("google photos", device="phone"))
    seen = await _run(orch, "open google photos on my phone")
    assert not [ev for ev in seen if ev.kind == "phone_open"]
    result = next(ev for ev in seen if ev.kind == "action_result").data
    assert result["ok"] is False and "phone" in result["output"]
    assert "from their iPhone" not in model.systems[0]


async def test_an_instant_open_from_the_phone_goes_to_the_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reflex would open Spotify on the computer; asked from the phone, it must not."""
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    orch, model = _orch(tmp_path, _open("spotify"), reflex=True)
    seen = await _run(orch, "open spotify", surface="phone")
    assert [ev.data["url"] for ev in seen if ev.kind == "phone_open"] == ["spotify://"]
    assert model.calls, "the model was asked, not the computer-side reflex"


async def test_five_apps_at_once_each_open_or_say_what_can(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn that failed on the iPhone: several apps in one go, one with no public link."""
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    wanted = ["whatsapp", "spotify", "calculator", "youtube", "google maps"]
    calls = [ToolCall(id=ulid(), name="open", arguments={"target": t}) for t in wanted]
    orch, _ = _orch(tmp_path, [ModelResponse(text="", tool_calls=calls), ModelResponse(text="Done.", tool_calls=[])])
    seen = await _run(orch, "open any five apps at random", surface="phone")
    assert [ev.data["name"] for ev in seen if ev.kind == "phone_open"] == ["whatsapp", "spotify", "youtube", "google maps"]
    missed = [ev.data for ev in seen if ev.kind == "action_result" and not ev.data["ok"]]
    assert len(missed) == 1 and "calculator" in missed[0]["output"] and "whatsapp" in missed[0]["output"]


async def test_only_the_first_app_is_said_to_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An iPhone opens one app per answer; Mikey must not claim all of them are open."""
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    calls = [ToolCall(id=ulid(), name="open", arguments={"target": t}) for t in ("whatsapp", "spotify")]
    orch, model = _orch(tmp_path, [ModelResponse(text="", tool_calls=calls), ModelResponse(text="Done.", tool_calls=[])])
    seen = await _run(orch, "open whatsapp and spotify", surface="phone")
    first, second = [ev.data["output"] for ev in seen if ev.kind == "action_result"]
    assert first.startswith("Opened whatsapp") and "link to tap" in second
    assert "google photos" in model.systems[0] and "Calculator" in model.systems[0]  # the list, up front


async def test_a_later_turn_sees_what_the_tools_did(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without this it said "I hadn't actually run anything" about a turn that had."""
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    orch, model = _orch(tmp_path, [*_open("google photos"), ModelResponse(text="Yes, sir.", tool_calls=[])])
    await _run(orch, "open google photos", surface="phone")
    await _run(orch, "did that work?", surface="phone")
    earlier = [m.text for m in model.calls[-1] if m.role == "assistant"]
    assert earlier and "open google photos: done" in earlier[-1]
