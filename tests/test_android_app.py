"""Putting the app on the phone, and the rules in it that keep others out."""

from __future__ import annotations

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from apps.android.install import give_brain, install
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
    assert any("install --no-incremental" in c for c in seen["commands"])  # or its icon gets a frame
    assert "--es token 's3cret'\"'\"'; reboot'" in seen["script"]  # and is one word to the phone


def test_other_accessibility_services_stay_on(phone: tuple[Android, dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    it, seen = phone
    monkeypatch.setattr(Android, "_shell", lambda self, c, seconds=30: seen["commands"].append(c) or ("com.x/.Talk\n" if "get secure" in c else ""))
    install(it, Path("a.apk"), "https://x", "t")
    assert "settings put secure enabled_accessibility_services com.x/.Talk:app.mikey/app.mikey.Hands" in seen["commands"]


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
    assert open_to_others[".Hands"] == "android.permission.BIND_ACCESSIBILITY_SERVICE"  # only Android itself


def test_the_light_and_the_answer_are_still_the_web_pages_own() -> None:
    """build.py turns the modules into plain scripts by dropping `export`."""
    web = Path(__file__).parents[1] / "apps/web"
    face = (APP / "assets/face.html").read_text("utf-8")
    for script, gives in (("reactor.js", ["reactor"]), ("answer.js", ["lead", "answer", "follow"])):
        lines = re.findall(r"^(?:import|export).*", (web / script).read_text("utf-8"), flags=re.M)
        assert [re.match(r"export function (\w+)\(", line)[1] for line in lines] == gives  # type: ignore[index]
        assert f'<script src="{script}">' in face


NOON = 12 * 60
ALONE = [
    # said, the minute of the day, what is done
    ("hey mikey what time is it", NOON, "time||0"),
    ("turn on the flashlight please", NOON, "torch_on||0"),
    ("set the volume to thirty five percent", NOON, "volume||35"),
    ("volume one hundred", NOON, "volume||100"),
    ("set a timer for ten minutes", NOON, "timer||600"),
    ("Set a timer for an hour and 20 minutes.", NOON, "timer||4800"),
    ("set a five minute timer for the pasta", NOON, "timer|pasta|300"),
    ("remind me in half an hour to call mum", NOON, "timer|call mum|1800"),
    ("remind me to exercise for five minutes at six", NOON, "alarm|exercise for 5 minutes|1080"),
    ("set a timer", NOON, "timer||-1"),
    ("wake me up at seven thirty", NOON, "alarm|time to wake up|450"),
    ("wake me up at six", 22 * 60, "alarm|time to wake up|360"),
    ("set an alarm for seven p m", NOON, "alarm||1140"),
    ("remind me to call mum at five", NOON, "alarm|call mum|1020"),
    ("remind me to call mum at five tomorrow", NOON, "alarm||-2"),  # not five in the morning
    ("remind me to call mum at eight tomorrow", NOON, "alarm|call mum|480"),
    ("set an alarm for quarter to one", NOON, "alarm||765"),
    ("set an alarm for friday at nine", NOON, "alarm||-2"),  # the phone's clock would ring tomorrow
    ("set an alarm for nine p m tomorrow", NOON, "alarm||-2"),  # and here tonight
    ("weather in new delhi tomorrow", NOON, "weather|new delhi|1"),
    ("what's the weather", NOON, "weather||0"),
    ("will it rain tomorrow in pune", NOON, "weather|pune|1"),
    ("open you tube", NOON, "open|you tube|0"),
    ("play lo fi on youtube", NOON, "youtube|lo fi|0"),
    ("who is albert einstein", NOON, "about|albert einstein|0"),
    ("what is the capital of japan", NOON, "about|capital of japan|0"),
    # These need the computer, and the last ones must not be sent to an encyclopedia.
    ("open excel on my laptop", NOON, "none"),
    ("what is seventeen times six", NOON, "sum|102|0"),
    ("what's two hundred and fifty divided by four", NOON, "sum|62.5|0"),
    ("fifteen percent of two hundred and six", NOON, "sum|30.9|0"),
    ("five over zero", NOON, "sum||-1"),
    ("what is the square root of two", NOON, "sum||-1"),
    ("what is three thousand times four", NOON, "sum||-1"),
    ("write an email to rahul", NOON, "none"),
    ("what is my password", NOON, "none"),
    ("who is she", NOON, "none"),
    ("tell me about my meetings", NOON, "none"),
]


#: Not matched above: for the small model, or only for the computer.
TALK = [
    ("why is the sky blue", True), ("how do i get a coffee stain out of a shirt", True), ("what is a computer", True),
    ("who wrote hamlet", True), ("who was the first person on the moon", True), ("i'm stressed about my exams", True),
    ("who is zorbin kalthrapp", False),  # it makes people up
    ("right and email to whole about the project", False), ("send a text to rahul", False), ("what's in the news", False),
    ("i want you to access for screen and play the game", False), ("play the game", False), ("read my latest mail", False),
    ("who plays the piano in that film", True), ("what did i write in my notes", False), ("open excel on my laptop", False),
]


def test_the_model_is_never_half_there(phone: tuple[Android, dict[str, Any]], tmp_path: Path) -> None:
    it, seen = phone
    (tmp_path / "brain.gguf").write_bytes(b"12345")
    assert give_brain(it, tmp_path / "brain.gguf")
    pushed, moved = seen["commands"][-2:]
    assert pushed.endswith("brain.gguf.part") and "brain.gguf.part /sdcard" in moved


@pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="needs a JDK")
def test_what_the_phone_does_without_the_computer(tmp_path: Path) -> None:
    (tmp_path / "Ask.java").write_text(
        "package app.mikey; class Ask { public static void main(String[] a) {"
        " for (int i = 0; i < a.length; i += 2) { Asked it = Asked.of(a[i], Integer.parseInt(a[i + 1]));"
        ' System.out.println(it == null ? "none|" + Asked.forTalk(a[i]) : it.what + "|" + it.text + "|" + it.n + "|" + Asked.forTalk(a[i])); } } }', "utf-8")
    subprocess.run(["javac", "-encoding", "utf-8", "-d", str(tmp_path), str(tmp_path / "Ask.java"),
                    str(APP / "src/app/mikey/Asked.java")], check=True)
    asked = [x for said, now, _ in ALONE for x in (said, str(now))] + [x for said, _ in TALK for x in (said, str(NOON))]
    did = subprocess.run(["java", "-cp", str(tmp_path), "app.mikey.Ask", *asked], check=True, capture_output=True, text=True)
    lines = [line.rpartition("|") for line in did.stdout.splitlines()]
    assert list(zip([said for said, _, _ in ALONE], [what for what, _, _ in lines], strict=False)) == [(s, d) for s, _, d in ALONE]
    assert [(said, talk == "true") for (said, _), (_, _, talk) in zip(TALK, lines[len(ALONE):], strict=True)] == TALK


def test_the_icon_is_the_one_the_web_app_has() -> None:
    svg = (Path(__file__).parents[1] / "apps/web/icon.svg").read_text("utf-8")
    back, stroke = re.findall(r'(?:fill|stroke)="(#\w+)"', svg)
    front = (APP / "res/drawable/icon_front.xml").read_text("utf-8")
    assert re.search(r'<path d="([^"]+)"', svg)[1] in front and f'startColor="{stroke.upper()}"' in front  # type: ignore[index]
    assert back.upper() in (APP / "res/values/colors.xml").read_text("utf-8")
