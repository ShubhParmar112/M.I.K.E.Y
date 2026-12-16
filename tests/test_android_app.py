"""Putting the app on the phone, and the rules in it that keep others out."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from apps.android.install import install
from core.reach.android import OWN_APP, Android, PhoneError

APP = Path(__file__).parents[1] / "apps/android"
NS = "{http://schemas.android.com/apk/res/android}"


@pytest.fixture
def phone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Android, dict[str, Any]]:
    seen: dict[str, Any] = {"commands": [], "script": "", "answers": "Broadcast completed: result=1", "refuses": ""}

    def adb(self: Android, *args: str, seconds: float = 30) -> str:
        seen["commands"].append(" ".join(args))
        if args[0] == "devices":
            return "List\nR1\tdevice\n"
        if seen["refuses"] and seen["refuses"] in args[-1]:
            raise PhoneError("refused")
        return ""

    def script(self: Android, lines: str) -> str:
        seen["script"] = lines
        return str(seen["answers"])

    monkeypatch.setattr(Android, "_adb", adb)
    monkeypatch.setattr(Android, "script", script)
    return Android(tmp_path), seen


def test_the_key_is_never_on_a_command_line(phone: tuple[Android, dict[str, Any]]) -> None:
    it, seen = phone
    assert install(it, Path("mikey.apk"), "https://me.ts.net", "s3cret'; reboot") == []
    assert not any("s3cret" in c for c in seen["commands"])
    assert "--es token 's3cret'\"'\"'; reboot'" in seen["script"]  # and is one word to the phone


def test_what_the_phone_refuses_is_left_to_the_person(phone: tuple[Android, dict[str, Any]]) -> None:
    it, seen = phone
    seen["refuses"] = "role add-role-holder"
    assert install(it, Path("a.apk"), "https://x", "t") == ["choose Mikey as the assistant app"]
    seen["answers"] = "result=0"
    with pytest.raises(PhoneError, match="did not take its key"):
        install(it, Path("a.apk"), "https://x", "t")


def test_no_other_app_can_point_it_at_another_computer() -> None:
    root = ET.parse(APP / "AndroidManifest.xml").getroot()
    assert root.get("package") == OWN_APP
    app = root.find("application")
    assert app is not None and app.get(f"{NS}allowBackup") == "false"  # the key stays on the phone
    open_to_others = {
        e.get(f"{NS}name"): e.get(f"{NS}permission") for e in app if e.get(f"{NS}exported") == "true"
    }
    assert open_to_others[".PairReceiver"] == "android.permission.DUMP"  # which only adb has
    assert {n for n, p in open_to_others.items() if p is None} == {".MainActivity", ".NoRecognition"}


def test_the_light_is_still_the_web_pages_own() -> None:
    """build.py turns the module into a plain script by dropping `export`."""
    light = (Path(__file__).parents[1] / "apps/web/reactor.js").read_text("utf-8")
    assert re.findall(r"^(?:import|export).*", light, flags=re.M) == ["export function reactor(canvas, working, most = 1100) {"]


def test_the_icon_is_the_one_the_web_app_has() -> None:
    svg = (Path(__file__).parents[1] / "apps/web/icon.svg").read_text("utf-8")
    back, stroke = re.findall(r'(?:fill|stroke)="(#\w+)"', svg)
    front = (APP / "res/drawable/icon_front.xml").read_text("utf-8")
    assert re.search(r'<path d="([^"]+)"', svg)[1] in front and stroke.upper() in front  # type: ignore[index]
    assert back.upper() in (APP / "res/values/colors.xml").read_text("utf-8")
