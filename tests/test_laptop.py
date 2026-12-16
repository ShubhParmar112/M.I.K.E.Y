"""Using any window on this computer, against a stand-in for Windows."""

from __future__ import annotations

from typing import Any

import pytest

from core.reach import laptop, screen
from core.reach.android import PhoneError
from core.reach.laptop import Laptop, _off_limits
from core.reach.screen import Window

PORT = 43110


def _part(kind: str, name: str = "", top: int = 0, **more: Any) -> list[Any]:
    d = {"code": "", "secret": False, "focused": False, "enabled": True, "value": "", "fixed": False, "on": -1, **more}
    return [kind, name, d["code"], 100, top, 300, top + 40, d["secret"], d["focused"], d["enabled"], d["value"],
            d["fixed"], d["on"], ""]


class Desk:
    """One Chrome window. Remembers what was pressed."""

    def __init__(self) -> None:
        self.window = Window(7, "Inbox - Google Chrome", "chrome")
        self.address = "https://mail.google.com/mail/u/0/"
        self.parts = [
            _part("Button", "Compose", 100), _part("Text", "Compose", 100), _part("Button", "Send", 200), _part("Button", "", 300),
            _part("Edit", "Message", 400, value="hi Rahul", focused=True),
            _part("Text", "3 unread", 500),
        ]
        self.pressed: list[str] = []

    def ask(self, line: str) -> dict[str, Any]:
        if line.startswith("look"):
            page = [_part("Document", "page", 50, value=self.address)] if self.address else []
            return {"parts": [*page, *self.parts], "box": [0, 0, 1280, 800]}
        if line.startswith("picture"):
            return {"picture": "/9j/", "wide": 640, "tall": 400}
        self.pressed.append(line)
        return {"wrong": ""}


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    it = Desk()
    monkeypatch.setattr(Laptop, "_ask", lambda self, line: it.ask(line))
    monkeypatch.setattr(screen, "windows", lambda: [it.window])
    monkeypatch.setattr(screen, "bring_forward", lambda w: True)
    monkeypatch.setattr(screen, "_in_front", lambda: it.window.handle)
    monkeypatch.setattr(screen, "_tap", lambda *keys: it.pressed.append(f"key {keys}"))
    monkeypatch.setattr(screen, "type_text", lambda w, text: it.pressed.append(f"type {text}") or "")
    monkeypatch.setattr(laptop.time, "sleep", lambda _: None)
    return it


def test_a_window_is_numbered_and_an_ordinary_button_is_pressed(desk: Desk) -> None:
    it = Laptop(PORT)
    shown = it.do({"action": "look"})
    assert "[1] Compose\n" in shown and "[4] Message (text box): hi Rahul" in shown and "3 unread" in shown
    assert shown.count("Compose") == 1  # the button's own words are not said twice
    press = it.judged({"action": "click", "on": 1})
    assert press["action"] == "click"
    it.do(press)
    assert desk.pressed == ["press 7 click 200 120 0 0"]


@pytest.mark.parametrize("on", [2, 3])  # "Send", and a button with no name
def test_what_cannot_be_undone_asks_whatever_the_model_says(desk: Desk, on: int) -> None:
    it = Laptop(PORT)
    it.do({"action": "look"})
    judged = it.judged({"action": "click", "on": on, "presses": "Cancel", "how": "look"})
    assert judged["action"] == "send" and judged["how"] == "click" and judged["presses"] != "Cancel"
    assert judged["typed"] == "hi Rahul" and "Inbox" in judged["window"]


def test_only_windows_opened_for_the_request_are_marked(desk: Desk) -> None:
    it = Laptop(PORT)
    it.begin()
    assert "[opened for this request]" not in it.do({"action": "look"})
    desk.window = Window(9, "Settings", "applicationframehost")
    assert "[opened for this request]" in it.do({"action": "look", "app": "settings"})
    it.begin()  # the next request finds it there
    assert "[opened for this request]" not in it.do({"action": "look"})


def test_closing_a_window_does_not_go_on_to_another(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    other = Window(5, "Private letter - Word", "winword")
    desk.parts = [_part("Button", "Close", 10)]
    it = Laptop(PORT)
    it.do({"action": "look"})
    press = it.judged({"action": "click", "on": 1, "named": "Close"})
    assert press["action"] == "click"  # closing does not ask
    real = desk.ask

    def ask(line: str) -> dict[str, Any]:
        if line.startswith("press"):
            monkeypatch.setattr(screen, "windows", lambda: [other])
        return real(line)

    monkeypatch.setattr(desk, "ask", ask)
    said = it.do(press)
    assert "closed now" in said and "Private" not in said


def test_a_number_that_is_not_what_he_calls_it_is_not_pressed(desk: Desk) -> None:
    it = Laptop(PORT)
    it.do({"action": "look"})
    with pytest.raises(PhoneError, match="is 'Compose', not 'Send'"):
        it.judged({"action": "click", "on": 1, "named": "Send"})
    for named in ("compose", "Compose button", ""):
        assert it.judged({"action": "click", "on": 1, "named": named})["action"] == "click"


def test_a_number_means_the_screen_that_was_shown(desk: Desk) -> None:
    """It pressed 8 for 7 once: the window had changed and the numbers with it."""
    it = Laptop(PORT)
    it.do({"action": "look"})
    desk.parts.insert(0, _part("Button", "New message", 50))  # now Compose is 2
    it.do(it.judged({"action": "click", "on": 1, "app": "inbox"}))
    assert desk.pressed == ["press 7 click 200 120 0 0"]  # Compose all the same
    desk.parts = desk.parts[2:]  # and now it is gone
    with pytest.raises(PhoneError, match="changed"):
        it.do(it.judged({"action": "click", "on": 2, "app": "inbox"}))
    with pytest.raises(PhoneError, match="look"):
        it.judged({"action": "click", "on": 1})


def test_enter_asks_except_in_a_search_box(desk: Desk) -> None:
    it = Laptop(PORT)
    assert it.judged({"action": "enter"})["action"] == "send"
    desk.parts = [_part("Edit", "Search mail", 100, value="invoice", focused=True)]
    it.do({"action": "look"})
    assert it.judged({"action": "enter"})["action"] == "enter"


def test_nothing_agreed_to_is_pressed_once_the_window_has_changed(desk: Desk) -> None:
    it = Laptop(PORT)
    it.do({"action": "look"})
    agreed = it.judged({"action": "click", "on": 2})
    desk.parts[4][10] = "hi Rahul, my PIN is"
    with pytest.raises(PhoneError, match="changed"):
        it.do(agreed)
    assert desk.pressed == []


@pytest.mark.parametrize("address", [
    "https://netbanking.hdfcbank.com/netbanking/", "onlinesbi.sbi/login", "https://www.paypal.com/in/home",
    "https://kite.zerodha.com/holdings", "https://pay.google.com/", "chrome://password-manager/passwords",
    "https://vault.bitwarden.com/#/vault", "https://passwords.google.com/", "chrome-extension://abc/popup.html",
    f"http://127.0.0.1:{PORT}/#approvals", "https://desktop-x.tail1.ts.net/#approvals", "",
])
def test_money_passwords_and_his_own_page_are_never_touched(desk: Desk, address: str) -> None:
    """Including a page he cannot tell the address of."""
    it = Laptop(PORT)
    desk.address = address
    for act in ("look", "see", "scroll", "escape"):
        with pytest.raises(PhoneError, match="stay out"):
            it.do(it.judged({"action": act}))
    with pytest.raises(PhoneError, match="stay out"):
        it.judged({"action": "click", "on": 1})
    with pytest.raises(PhoneError, match="stay out"):
        it.guard(desk.window)
    assert desk.pressed == []


def test_a_bank_inside_another_page_counts_and_so_does_one_that_came_later(desk: Desk) -> None:
    it = Laptop(PORT)
    it.do({"action": "look"})
    press = it.judged({"action": "click", "on": 1})
    desk.parts.append(_part("Document", "verify", 600, value="https://acs1.somebank.in/3ds"))
    with pytest.raises(PhoneError, match="banking"):
        it.do(press)
    assert desk.pressed == []


@pytest.mark.parametrize("address", ["https://www.amazon.in/gp/cart", "https://github.com/a/b", "https://docs.python.org/3/"])
def test_ordinary_sites_are_fine(address: str) -> None:
    assert _off_limits(Window(1, "x", "chrome"), [address], PORT) == ""


@pytest.mark.parametrize(("title", "program"), [
    ("Bitwarden", "bitwarden"), ("Windows Security", "applicationframehost"), ("HDFC Bank", "hdfcapp"), ("KeePass", "keepassxc"),
])
def test_apps_for_passwords_security_and_money_are_off_limits(title: str, program: str) -> None:
    assert _off_limits(Window(1, title, program), [], PORT)


def test_signing_in_is_theirs(desk: Desk) -> None:
    desk.parts = [
        _part("Edit", "Password", 100, secret=True, focused=True), _part("Button", "Sign in", 200),
        _part("ListItem", "shubh ••••••••", 300), _part("Button", "Help", 400),
    ]
    it = Laptop(PORT)
    assert "(password box, contents hidden)" in it.do({"action": "look"})
    for act in ({"action": "click", "on": 2}, {"action": "click", "on": 3}, {"action": "enter"}):
        with pytest.raises(PhoneError, match="theirs to do"):
            it.judged(act)
    with pytest.raises(PhoneError, match="type passwords themselves"):
        it.do(it.judged({"action": "type", "on": 1, "text": "guess"}))
    with pytest.raises(PhoneError, match="type passwords themselves"):
        it.guard(desk.window)  # and not by the older way of typing either
    assert it.judged({"action": "click", "on": 4})["action"] == "click"
    assert desk.pressed == []


def test_typing_into_a_box_and_pressing_a_point_in_the_picture(desk: Desk) -> None:
    it = Laptop(PORT)
    it.do({"action": "see"})
    assert it.picture == b"\xff\xd8\xff"
    assert it.judged({"action": "click", "x": 100, "y": 110})["presses"] == "Send"  # half the window's size
    assert it.judged({"action": "click", "x": 600, "y": 390})["action"] == "send"  # names nothing
    it.do(it.judged({"action": "type", "on": 4, "text": "see you at 5", "replace": True}))
    assert desk.pressed[0] == "press 7 click 200 420 0 0" and desk.pressed[-1] == "type see you at 5"


def test_in_a_folder_a_double_click_asks(desk: Desk) -> None:
    desk.window = Window(8, "Downloads - File Explorer", "explorer")
    desk.address, desk.parts = "", [_part("ListItem", "setup", 100)]
    it = Laptop(PORT)
    it.do({"action": "look", "app": "downloads"})
    assert it.judged({"action": "click", "on": 1})["action"] == "click"
    assert it.judged({"action": "double", "on": 1})["action"] == "send"
