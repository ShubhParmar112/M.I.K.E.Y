"""The Android phone Mikey uses by himself, against a stand-in that behaves like adb."""

from __future__ import annotations

import re
import shlex
import threading
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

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
from core.reach import android
from core.reach.android import Android, Item, PhoneError, is_final, read_screen
from core.reflex.reflex import Reflex
from core.storage.db import Database
from core.trace.store import TraceStore


def _node(inner: str = "", **attrs: str) -> str:
    said = {"class": "android.view.View", "package": "com.whatsapp", "bounds": "[0,0][1080,2400]", **attrs}
    return f"<node {' '.join(f'{k.replace('_', '-')}={quoteattr(v)}' for k, v in said.items())}>{inner}</node>"


class Phone:
    """WhatsApp with two chats. Remembers every command, and what was sent."""

    def __init__(self) -> None:
        self.at, self.box, self.sent, self.commands = "home", "", [], []  # type: ignore[var-annotated]
        self.other_text = "are you coming?"

    def xml(self) -> str:
        if self.at == "home":
            inner = _node(text="Launcher", package="com.oppo.launcher")
        elif self.at == "chats":
            inner = _node(
                _node(text="Rahul") + _node(text="please send the notes"),
                clickable="true", bounds="[0,300][1080,500]",
            )
        else:
            inner = (
                _node(text="Rahul") + _node(text=self.other_text)
                + _node(**{"class": "android.widget.EditText"}, text=self.box, resource_id="com.whatsapp:id/entry",
                        clickable="true", focused="true", bounds="[0,2200][900,2400]")
                + _node(content_desc="Send", clickable="true", bounds="[900,2200][1080,2400]")
            )
        return f"<?xml version='1.0'?><hierarchy rotation='0'>{_node(inner)}</hierarchy>"

    def adb(self, *args: str, seconds: float = 30) -> str:
        if args[0] == "devices":
            return "List of devices attached\nREALME1\tdevice\n"
        command = args[-1]
        self.commands.append(command)
        if "uiautomator" in command:
            return self.xml() + f"\n mCurrentFocus={self.at}\n"
        if command.startswith("dumpsys window | grep mCurrentFocus"):
            return f" mCurrentFocus={self.at}\n"
        if "dumpsys power" in command:
            return "mWakefulness=Awake"
        if "query-activities" in command:
            return "  com.whatsapp/.Main\n  com.oppo.camera/.Camera\n"
        if command.startswith("am start"):
            self.at = "chats"
        elif command == "input tap 540 400":
            self.at = "chat"
        elif command.startswith("input text"):
            self.box += shlex.split(command)[2].replace("%s", " ")
        elif command == "input tap 990 2300":
            self.sent.append(self.box)
            self.box = ""
        return ""


@pytest.fixture
def phone(monkeypatch: pytest.MonkeyPatch) -> Phone:
    it = Phone()
    monkeypatch.setattr(Android, "_adb", lambda self, *a, **k: it.adb(*a, **k))
    monkeypatch.setattr(Android, "_quick", lambda self: "")
    monkeypatch.setattr(android.time, "sleep", lambda _: None)
    return it


@pytest.mark.parametrize(
    ("label", "app", "final"),
    [
        ("Send", "com.whatsapp", True), ("Place order · ₹499 with all taxes", "com.shop", True),
        ("Pay now", "com.shop", True), ("Delete for everyone", "com.whatsapp", True),
        ("", "com.whatsapp", True),  # nothing says what it does
        ("Rahul · could you please send the notes", "com.whatsapp", False), ("Search", "com.whatsapp", False),
        ("Clear query", "com.android.settings", False), ("Clear chat", "com.whatsapp", True),
        ("History", "com.phonepe.app", True), ("Home", "com.google.android.apps.nbu.paisa.user", True),
    ],
)
def test_presses_that_cannot_be_undone_are_recognised(label: str, app: str, final: bool) -> None:
    assert is_final(Item(label, "", (0, 0, 9, 9)), app) is final


def test_a_password_is_neither_shown_nor_typed(phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    box = _node(**{"class": "android.widget.EditText"}, text="hunter2", password="true", focused="true")
    monkeypatch.setattr(phone, "xml", lambda: f"<hierarchy>{box}</hierarchy>")
    it = Android(tmp_path)
    assert "hunter2" not in it.look().text() and "password box" in it.look().text()
    with pytest.raises(PhoneError, match="types passwords themselves"):
        it.do(it.judged({"action": "type", "on": 1, "text": "guess"}))
    assert not any(c.startswith("input") for c in phone.commands)


def test_the_model_cannot_describe_a_press_as_harmless(phone: Phone, tmp_path: Path) -> None:
    phone.at, phone.box = "chat", "I'll be late"
    judged = Android(tmp_path).judged({"action": "tap", "on": 2, "presses": "Cancel", "how": "look", "typed": ""})
    assert judged["action"] == "send" and judged["how"] == "tap"
    assert (judged["presses"], judged["typed"]) == ("Send", "I'll be late") and "Rahul" in judged["screen"]


def test_his_own_app_is_never_pressed(phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phone, "xml", lambda: f"<hierarchy>{_node(package='app.mikey', text='Allow', clickable='true')}</hierarchy>")
    it = Android(tmp_path)
    it.look()
    for act in ({"action": "tap", "on": 1}, {"action": "tap", "x": 5, "y": 5}, {"action": "enter"}):
        with pytest.raises(PhoneError, match="my own app"):
            it.judged(act)
    assert it.judged({"action": "home"}) == {"action": "home"}


def test_a_number_has_to_match_its_name(phone: Phone, tmp_path: Path) -> None:
    phone.at = "chats"
    it = Android(tmp_path)
    assert it.judged({"action": "tap", "on": 1, "named": "Rahul"})["action"] == "tap"
    with pytest.raises(PhoneError, match="not 'Priya'"):
        it.judged({"action": "tap", "on": 1, "named": "Priya"})


def test_nothing_is_pressed_once_the_screen_has_changed(phone: Phone, tmp_path: Path) -> None:
    phone.at, phone.box = "chat", "yes"
    it = Android(tmp_path)
    agreed = it.judged({"action": "tap", "on": 2})
    phone.box = "yes, and my address is"  # somebody typed while the card was waiting
    with pytest.raises(PhoneError, match="screen changed"):
        it.do(agreed)
    assert phone.sent == []


def test_an_ordinary_press_is_stopped_when_another_window_comes_up(phone: Phone, tmp_path: Path) -> None:
    phone.at = "chats"
    it = Android(tmp_path)
    press = it.judged({"action": "tap", "on": 1})
    assert press["action"] == "tap"
    phone.at = "home"
    with pytest.raises(PhoneError, match="screen changed"):
        it.do(press)
    assert not any(c.startswith("input tap") for c in phone.commands)


def test_a_sleeping_phone_is_woken_and_a_locked_one_is_said(phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = phone.adb
    state = {"locked": "mWakefulness=Asleep mDreamingLockscreen=true"}

    def adb(*args: str, seconds: float = 30) -> str:
        if "mWakefulness" in args[-1]:
            return state["locked"]
        return real(*args)

    monkeypatch.setattr(phone, "adb", adb)
    with pytest.raises(PhoneError, match="locked"):
        Android(tmp_path).do({"action": "home"})
    assert "input keyevent 224; wm dismiss-keyguard" in phone.commands and "input keyevent 3" not in phone.commands


def test_text_reaches_the_phone_as_written_and_never_as_a_command(phone: Phone, tmp_path: Path) -> None:
    phone.at = "chat"
    it = Android(tmp_path)
    said = "it’s 50%sure; $(reboot) & `rm -rf /` \"ok\""
    it.look()
    it.do(it.judged({"action": "type", "on": 1, "text": said}))
    assert phone.box == said.replace("’", "'")
    with pytest.raises(PhoneError, match="English letters"):
        it.do(it.judged({"action": "type", "on": 1, "text": "नमस्ते"}))


@pytest.mark.parametrize("link", ["intent:#Intent;end", "file:///sdcard/x", "javascript:alert(1)", "upi://pay?pa=x@y"])
def test_links_that_run_or_pay_are_refused(phone: Phone, tmp_path: Path, link: str) -> None:
    with pytest.raises(PhoneError, match="not opened"):
        Android(tmp_path).do({"action": "open", "target": link})
    assert not any(c.startswith("am start") for c in phone.commands)


def _game(phone: Phone, monkeypatch: pytest.MonkeyPatch, app: str = "com.king.candy", game: str = "true") -> None:
    monkeypatch.setattr(phone, "xml", lambda: f"<hierarchy>{_node(package=app)}</hierarchy>\ngame={game}")
    monkeypatch.setattr(Android, "_photo", lambda self: b"\x89PNG board")


def test_a_game_is_seen_as_a_picture_and_played_without_asking(phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _game(phone, monkeypatch)
    it = Android(tmp_path)
    assert "picture" in it.do(it.judged({"action": "look"})) and it.picture
    move = it.judged({"action": "drag", "x": 100, "y": 900, "to_x": 220, "to_y": 900, "note": "three reds"})
    assert move["action"] == "drag"
    it.do(move)
    assert "input swipe 100 900 220 900 250" in phone.commands
    with pytest.raises(PhoneError, match="outside"):
        it.judged({"action": "tap", "x": 5000, "y": 1})


def test_a_game_takes_several_moves_at_once_at_the_pictures_scale(
    phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _game(phone, monkeypatch)
    monkeypatch.setattr(Android, "_photo", lambda self: b"\xff\xd8 small")  # 648 wide, of 1080
    it = Android(tmp_path)
    assert "648 wide, 1440 tall" in it.do({"action": "look"})
    moves = [{"x": 60, "y": n, "to_x": 120, "to_y": n} for n in (300, 600, 900, 1200)]
    it.do(it.judged({"action": "drag", "moves": moves}))
    assert [c for c in phone.commands if "swipe" in c] == [
        f"input swipe 100 {y} 200 {y} 250" for y in (500, 1000, 1500)  # and no fourth
    ]
    _game(phone, monkeypatch, "com.chat.custom", "false")
    it.look()
    with pytest.raises(PhoneError, match="only for games"):
        it.judged({"action": "drag", "moves": moves})


@pytest.mark.parametrize(("app", "game"), [("com.chat.custom", "false"), ("com.mybank.game", "true")])
def test_a_nameless_point_asks_outside_games_and_in_money_apps(
    phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str, game: str
) -> None:
    _game(phone, monkeypatch, app, game)
    assert Android(tmp_path).judged({"action": "tap", "x": 100, "y": 900})["action"] == "send"


def test_a_point_on_a_named_button_is_judged_as_that_button(phone: Phone, tmp_path: Path) -> None:
    phone.at = "chat"
    judged = Android(tmp_path).judged({"action": "tap", "x": 990, "y": 2300})
    assert (judged["action"], judged["presses"]) == ("send", "Send")


def test_the_kept_reader_is_started_again_when_it_has_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Any] = []

    class Reader:
        def __init__(self, adb: str, serial: str) -> None:
            started.append(self)

        def read(self) -> str | None:
            return None if self is started[0] else "<hierarchy></hierarchy>"

    monkeypatch.setattr(android, "_Reader", Reader)
    monkeypatch.setattr(Android, "_adb", lambda self, *a, **k: "" if a[0] != "devices" else "List\nR1\tdevice\n")
    assert Android(tmp_path)._quick() == "<hierarchy></hierarchy>" and len(started) == 2


def test_a_ready_made_message_may_have_spaces(phone: Phone, tmp_path: Path) -> None:
    Android(tmp_path).do({"action": "open", "target": "sms:5550100?body=hello from Mikey"})
    assert any("'sms:5550100?body=hello%20from%20Mikey'" in c for c in phone.commands)


def test_an_unknown_app_gets_the_list_and_bad_xml_is_said() -> None:
    with pytest.raises(PhoneError, match="would not say"):
        read_screen("ERROR: could not get idle state.")


def _orch(tmp_path: Path, script: list[ModelResponse]) -> tuple[Orchestrator, FakeAdapter, ApprovalRegistry]:
    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    events, model, approvals = EventStore(db), FakeAdapter(script), ApprovalRegistry()
    return Orchestrator(
        config, MemoryStore(db, events), TraceStore(db), PolicyEngine(db), ModelGateway(model),
        ExecutorClient(config.workspace), approvals, reflex=Reflex(config, events, apps=lambda: {"whatsapp": "x"}),
    ), model, approvals


def _do(*many: dict[str, Any]) -> ModelResponse:
    return ModelResponse(text="", tool_calls=[ToolCall(ulid(), "android", a) for a in many])


@pytest.mark.parametrize("agrees", [True, False])
async def test_a_message_is_written_alone_and_sent_only_when_agreed(
    phone: Phone, tmp_path: Path, agrees: bool
) -> None:
    orch, model, approvals = _orch(tmp_path, [
        _do({"action": "open", "target": "whatsapp"}), _do({"action": "tap", "on": 1}),
        _do({"action": "type", "on": 1, "text": "I'll be late"}), _do({"action": "tap", "on": 2}),
        ModelResponse(text="Done, sir.", tool_calls=[]),
    ])
    cards = []
    async for ev in orch.run_turn("s", "open whatsapp on my realme and tell Rahul I'll be late"):
        if ev.kind == "approval_request":
            assert phone.sent == []
            cards.append(ev.data)
            approvals.resolve(ev.data["approval_id"], agrees, "once")
    [card] = cards  # opening, choosing the chat and typing never asked
    assert card["args"]["typed"] == "I'll be late" and "Rahul" in card["args"]["screen"]
    assert phone.sent == (["I'll be late"] if agrees else [])
    results = [m.text for m in model.calls[-1] if m.role == "tool_result"]
    assert sum("On the Android phone now" in r for r in results) == 1
    # What an earlier screen said is remembered; its numbers, which now mean other buttons, are not.
    assert "please send the notes" in results[0] and "[1]" not in results[0]


@pytest.mark.parametrize(("buttons", "app", "game", "asks"), [
    (["OK"], "com.mail", "false", False), (["OK", "Close"], "com.mail", "false", False),
    (["OK", "Cancel"], "com.mail", "false", True), (["OK"], "com.mybank", "false", True),
    (["Yes"], "com.mail", "false", True), (["Send"], "com.pool", "true", True),
    ([""], "com.pool", "true", False), ([""], "com.mail", "false", True), ([""], "com.mybank.game", "true", True),
])
def test_a_notice_and_an_advert_do_not_ask_but_a_decision_does(
    phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, buttons: list[str], app: str, game: str, asks: bool
) -> None:
    inside = "".join(_node(text=b, clickable="true", bounds=f"[0,{n}00][900,{n}90]") for n, b in enumerate(buttons, 1))
    monkeypatch.setattr(phone, "xml", lambda: f"<hierarchy>{_node(inside, package=app)}</hierarchy>\ngame={game}")
    assert (Android(tmp_path).judged({"action": "tap", "on": 1})["action"] == "send") is asks


async def test_a_game_with_one_line_of_text_is_seen_after_every_move(
    phone: Phone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _game(phone, monkeypatch)
    of_all = _node(package="com.pool", text="Game view")
    monkeypatch.setattr(phone, "xml", lambda: f"<hierarchy>{of_all}</hierarchy>\ngame=true")
    orch, model, _ = _orch(tmp_path, [
        _do({"action": "look"}), _do({"action": "tap", "x": 5, "y": 5}), ModelResponse(text="Won.", tool_calls=[]),
    ])
    async for _ in orch.run_turn("s", "play the game on my phone"):
        pass
    first, second = [m for m in model.calls[-1] if m.role == "tool_result"]
    assert "Game view" in second.text and second.picture
    assert not first.picture and "you were shown a picture of it then" in first.text


async def test_nothing_is_pressed_while_another_request_waits_for_a_yes(phone: Phone, tmp_path: Path) -> None:
    """Or one conversation could press Allow for the other."""
    phone.at = "chats"
    orch, _, approvals = _orch(tmp_path, [_do({"action": "tap", "on": 1}), ModelResponse("ok", [])])
    approvals.create("other", {"approval_id": "other"})
    seen = [ev async for ev in orch.run_turn("s", "open Rahul's chat on my phone")]
    [result] = [ev.data for ev in seen if ev.kind == "action_result"]
    assert not result["ok"] and "waiting for their approval" in result["output"]
    assert not any(c.startswith("input") for c in phone.commands)


async def test_one_press_per_look(phone: Phone, tmp_path: Path) -> None:
    """A second press in the same reply was chosen from a screen that is gone."""
    phone.at = "chats"
    orch, _, _ = _orch(tmp_path, [_do({"action": "tap", "on": 1}, {"action": "tap", "on": 2}), ModelResponse("ok", [])])
    seen = [ev async for ev in orch.run_turn("s", "open Rahul's chat on my phone")]
    first, second = [ev.data for ev in seen if ev.kind == "action_result"]
    assert first["ok"] and not second["ok"] and "one action at a time" in second["output"]
    assert phone.sent == []


# --- through his own app, with no adb ---------------------------------------------


def _app_phone(it: Android, phone: Phone, stop: threading.Event) -> threading.Thread:
    """Hands.java, as far as the computer can tell."""
    def live() -> None:
        came: dict[str, Any] = {}
        while not stop.is_set():
            what = it.app.poll(came, wait=0.05)
            came = {}
            if not what:
                continue
            done = {k: v for k, v in what.items() if k != "id"}
            phone.commands.append(done)  # type: ignore[arg-type]
            said = {"look": phone.xml() + f"\nmCurrentFocus={phone.at}\n", "window": f"mCurrentFocus={phone.at}",
                    "awake": "mWakefulness=Awake", "apps": "  com.whatsapp/.Main\n"}.get(done["do"], "")
            if done["do"] == "start":
                phone.at = "chats"
            elif done["do"] == "swipe" and done["y"] == 400:
                phone.at = "chat"
            elif done["do"] == "type":
                phone.box += done["text"]
            came = {"id": what["id"], "said": said}
    thread = threading.Thread(target=live, daemon=True)
    thread.start()
    return thread


def test_without_adb_his_own_app_does_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    phone, stop = Phone(), threading.Event()

    def gone(self: Android, *args: str, seconds: float = 30) -> str:
        return "List of devices attached\n"

    monkeypatch.setattr(Android, "_adb", gone)
    it = Android(tmp_path)
    with pytest.raises(PhoneError, match="not connected"):
        it.look()
    thread = _app_phone(it, phone, stop)
    while not it.app.here():
        pass
    try:
        for step in ({"action": "open", "target": "whatsapp"}, {"action": "tap", "on": 1}, {"action": "type", "on": 1, "text": "100% s"}):
            it.do(it.judged(step))
        assert phone.box == "100% s"
        assert {"do": "start", "app": "com.whatsapp"} in phone.commands
        assert it.judged({"action": "tap", "on": 2})["action"] == "send"  # and what asks is the same
    finally:
        stop.set()
        thread.join(2)


def test_every_command_there_is_has_its_likeness_in_the_app() -> None:
    """Or it would be sent to an adb that is not there."""
    source = Path(android.__file__).read_text("utf-8")
    used = re.findall(r'self\._shell\(\s*f?"([^"]+)"', source)
    assert len(used) > 8
    for command in used:
        plain = re.sub(r"\{.*\}" if "quote" in command else r"\{[^}]*\}", "1", command)
        if plain.startswith(("input swipe ", "input keyevent 123")):
            plain = "input swipe 1 1 1 1 1" if "swipe" in plain else plain
        if plain.startswith("getprop") or "addr show" in plain:
            continue  # setting up the cable
        assert android._as_asked(plain) is not None, command
