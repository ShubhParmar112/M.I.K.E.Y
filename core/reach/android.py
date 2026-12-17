"""An Android phone that Mikey uses by himself, over adb.

He reads the screen as text, the way a screen reader does, and taps, types and swipes.
Two things make that safe enough to do without asking every time. A press that cannot be
taken back ("Send", "Pay", "Delete") is recognised here, from the button itself, and
becomes `send`, which is asked about: the model is not trusted to say so. And such a press
reads the whole screen again first, so it lands on what was agreed to or nowhere.

Android takes five seconds to start its screen reader, so one is kept running: our own
(android_reader/), because the usual one, uiautomator2, opens a port without a password to
everyone on the same network.

A screen with nothing to read, such as a game's, comes with a picture instead, and is used
by tapping and dragging at points in it. A picture has no button names to judge by, so a
point that names nothing is asked about, except in what Android itself has down as a game.
shortcut: button names are recognised in English; add others if the phone's language changes.
"""

from __future__ import annotations

import base64
import os
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.reach import cue as cue_game

PORT = 5555
#: His own app there: it has the buttons that say yes to him.
OWN_APP = "app.mikey"
MAX_SCREEN = 5_000
AWAKE_S = 10  # shorter than any phone takes to turn its screen off
PICTURE_SHORT = 648  # the shorter side, as Reader.java sends it
MAX_TEXT = 2_000
#: Longer than a search anybody means: it could be carrying text out in an address.
MAX_SEARCH = 200

ACTIONS = ("look", "see", "open", "tap", "hold", "drag", "type", "swipe", "back", "home", "enter", "notifications", "aim", "send")
#: The window in front. Quick, so it can be checked before every press.
_FRONT = "dumpsys window | grep mCurrentFocus; true"
_KEYS = {"back": 4, "home": 3, "enter": 66}
_STATE = "dumpsys power | grep mWakefulness=; dumpsys window | grep mDreamingLockscreen; true"
_WAKE = "input keyevent 224; wm dismiss-keyguard"
#: How long adb is left alone once it was not there, before it is tried again.
NO_ADB_S = 60

#: Words on a button that does something nobody can take back.
_FINAL = (
    r"send|post|publish|share|submit|pay|buy|purchase|order|checkout|book|donate|transfer|withdraw|"
    r"subscribe|call|dial|answer|delete|remove|erase|clear (?:all|chat|data|history|storage)|reset|uninstall|install|update|format|"
    r"confirm|ok|okay|yes|accept|agree|allow|while using the app|only this time|log ?out|sign ?out|"
    r"block|report|leave|unfriend|unfollow|discard|deactivate|turn off|place order|proceed|"
    r"don'?t save|shut ?down|restart|empty|eject|run|push|commit|merge"
)
_FINAL_FIRST = re.compile(rf"(?:{_FINAL})\b", re.I)
_FINAL_ANY = re.compile(rf"\b(?:{_FINAL})\b", re.I)
#: Apps where every press asks: money.
_MONEY = re.compile(
    r"bank|upi|paisa|phonepe|paytm|\bpay\b|wallet|paypal|cred\b|zerodha|groww|upstox|binance|coin|"
    r"mobikwik|yono|stocks?|trading", re.I,
)
#: Links that would run something or move money instead of showing a page.
_LINK = re.compile(r"(?:https?|tel|sms|smsto|mailto|geo|market|whatsapp|googlechrome)://?\S+|(?:tel|sms|smsto|mailto|geo):\S+", re.I)
#: Names people use that are not in the package's own name.
_PACKAGES = {
    "gmail": "com.google.android.gm", "play store": "com.android.vending", "x": "com.twitter.android",
    "twitter": "com.twitter.android", "messenger": "com.facebook.orca", "facebook": "com.facebook.katana",
    "google": "com.google.android.googlequicksearchbox", "phone": "com.google.android.dialer",
    "google photos": "com.google.android.apps.photos", "maps": "com.google.android.apps.maps",
    "google maps": "com.google.android.apps.maps", "drive": "com.google.android.apps.docs",
    "google drive": "com.google.android.apps.docs", "whatsapp": "com.whatsapp",
}
_PLAIN = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "₹": "Rs ", "\n": " ", "\t": " "})


class PhoneError(RuntimeError):
    """Why the phone could not be used, in words for the person."""


class AppHands:
    """His app on the phone, which asks here for what to do next (apps/android, Hands.java)."""

    POLL_S = 25.0

    def __init__(self) -> None:
        self._turn = threading.Condition()
        self._one = threading.Lock()
        self._asked: dict[str, Any] | None = None
        self._came: dict[str, Any] | None = None
        self._waiting = 0
        self._last = -1e9

    def here(self) -> bool:
        return self._waiting > 0 or time.monotonic() - self._last < 5

    def poll(self, came: dict[str, Any], wait: float = POLL_S) -> dict[str, Any]:
        """The phone's side: what came of the last, for the next. {} when there is none yet."""
        with self._turn:
            if came.get("id") and self._asked and came["id"] == self._asked["id"]:
                self._came, self._asked = came, None
                self._turn.notify_all()
            self._waiting += 1
            try:
                self._turn.wait_for(lambda: self._asked is not None and not self._asked.get("taken"), wait)
                if self._asked is None or self._asked.get("taken"):
                    return {}
                self._asked["taken"] = True
                return {k: v for k, v in self._asked.items() if k != "taken"}
            finally:
                self._waiting -= 1
                self._last = time.monotonic()

    def ask(self, what: dict[str, Any], seconds: float = 20) -> str:
        with self._one, self._turn:
            self._asked, self._came = {"id": secrets.token_hex(6), **what}, None
            self._turn.notify_all()
            self._turn.wait_for(lambda: self._came is not None, seconds)
            came, self._asked, self._came = self._came, None, None
        if came is None:
            raise PhoneError("the Android phone did not answer in time")
        if came.get("error"):
            raise PhoneError(f"the Android phone refused: {str(came['error'])[:300]}")
        return str(came.get("said", ""))


def _as_asked(command: str) -> dict[str, Any] | None:
    """A shell command of this file, as his app is asked for the same. Every one there is."""
    if command == _FRONT:
        return {"do": "window"}
    if command == _STATE:
        return {"do": "awake"}
    if command == _WAKE:
        return {"do": "wake"}
    word = shlex.split(command)
    match word:
        case ["input", "tap", x, y]:
            return {"do": "swipe", "x": int(x), "y": int(y), "to_x": int(x), "to_y": int(y), "ms": 60}
        case ["input", "swipe", x, y, to_x, to_y, ms]:
            return {"do": "swipe", "x": int(x), "y": int(y), "to_x": int(to_x), "to_y": int(to_y), "ms": int(ms)}
        case ["input", "keyevent", "123", *_]:
            return {"do": "clear"}
        case ["input", "keyevent", key]:
            return {"do": next((name for name, n in _KEYS.items() if str(n) == key), "?")}
        case ["input", "text", text]:
            return {"do": "type", "text": text.replace("%s", " ")}
        case ["cmd", "statusbar", "expand-notifications"]:
            return {"do": "notifications"}
        case ["cmd", "package", "query-activities", *_]:
            return {"do": "apps"}
        case ["am", "start", "-n", name]:
            return {"do": "start", "app": name.partition("/")[0]}
        case ["am", "start", "-a", _, "-d", link]:
            return {"do": "start", "link": link}
        case ["monkey", "-p", name, *_]:
            return {"do": "start", "app": name}
    return None


@dataclass(frozen=True)
class Item:
    """Something on the screen that can be pressed or typed into."""

    label: str
    name: str  # what the app's own code calls it
    box: tuple[int, int, int, int]
    field: bool = False
    password: bool = False
    focused: bool = False
    text: str = ""


@dataclass(frozen=True)
class Screen:
    app: str
    lines: tuple[str, ...]
    items: tuple[Item, ...]
    size: tuple[int, int]
    window: str = ""  # Android's own name for the window in front
    game: bool = False

    @property
    def field(self) -> Item | None:
        fields = [i for i in self.items if i.field]
        return next((i for i in fields if i.focused), fields[0] if len(fields) == 1 else None)

    def text(self) -> str:
        shown = "\n".join(self.lines)
        if len(shown) > MAX_SCREEN:
            shown = shown[:MAX_SCREEN] + "\n(more below: swipe up)"
        return f"On the Android phone now ({self.app}):\n{shown or '(nothing to read: it draws its own screen)'}"


def find_adb() -> str | None:
    """Android's own tool for this: from the PATH, or from the Android SDK."""
    if found := os.environ.get("MIKEY_ADB") or shutil.which("adb"):
        return found
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe"
    return str(sdk) if sdk.is_file() else None


def _front(said: str) -> str:
    return " ".join(re.findall(r"mCurrentFocus=.*\S", said))


def read_screen(xml: str) -> Screen:
    """The screen from what Android's accessibility service says is on it."""
    start, end = xml.find("<hierarchy"), xml.rfind("</hierarchy>")
    if start < 0 or end < 0:
        raise PhoneError("the phone would not say what is on its screen (a playing video can cause that)")
    root = ET.fromstring(xml[start:end + 12])
    lines: list[str] = []
    items: list[Item] = []

    def own(node: ET.Element) -> str:
        return " ".join((node.get("text") or node.get("content-desc") or "").split())

    def pressable(node: ET.Element) -> bool:
        return any(node.get(k) == "true" for k in ("clickable", "long-clickable", "checkable")) or is_field(node)

    def is_field(node: ET.Element) -> bool:
        return (node.get("class") or "").endswith(("EditText", "AutoCompleteTextView"))

    def inside(node: ET.Element) -> list[str]:
        said = [own(node)] if own(node) else []
        for child in node:
            if not pressable(child):
                said += inside(child)
        return said

    def walk(node: ET.Element, spoken: bool) -> None:
        pressed = pressable(node)
        if pressed:
            box = [int(n) for n in re.findall(r"-?\d+", node.get("bounds") or "")]
            if len(box) == 4 and box[2] > box[0] and box[3] > box[1]:
                name = (node.get("resource-id") or "").rpartition("/")[2].replace("_", " ")
                secret = node.get("password") == "true"
                label = "" if secret else " · ".join(dict.fromkeys(inside(node)))[:160]
                items.append(Item(
                    label, name, (box[0], box[1], box[2], box[3]), is_field(node), secret,
                    node.get("focused") == "true", "" if secret else (node.get("text") or ""),
                ))
                kind = " (password box)" if secret else " (text box)" if is_field(node) else ""
                if node.get("checkable") == "true":
                    kind += " (on)" if node.get("checked") == "true" else " (off)"
                lines.append(f"[{len(items)}] {label or name or 'unlabelled button'}{kind}")
        elif not spoken and own(node):
            lines.append(own(node)[:400])
        for child in node:
            walk(child, spoken or pressed)

    walk(root, False)
    first = next((n for n in root.iter("node")), None)
    size = [int(n) for n in re.findall(r"\d+", (first.get("bounds") if first is not None else "") or "")]
    return Screen(
        (first.get("package") if first is not None else "") or "unknown", tuple(lines), tuple(items),
        (size[2], size[3]) if len(size) == 4 else (1080, 2400), _front(xml[end + 12:]),
        "game=true" in xml[end + 12:],
    )


def is_final(item: Item | None, app: str) -> bool:
    """Whether pressing this may do something that cannot be taken back."""
    if _MONEY.search(app.replace(".", " ")) or item is None:
        return True
    if item.field:
        return False
    said = item.label or item.name
    # A chat called "Rahul · please send it" is not a Send button, so longer text has to start with the word.
    return not said or bool(_FINAL_FIRST.match(said) or (len(said.split()) <= 4 and _FINAL_ANY.search(said)))


#: What stands beside an OK that decides something. A notice has only the OK.
_OR_NOT = re.compile(r"cancel|no|not now|no,? thanks|don'?t\b.*|deny|dismiss|back|never|later", re.I)


def _harmless(item: Item, screen: Screen) -> bool:
    """What `is_final` asks about by its name, or for want of one, and the rest of the screen clears."""
    if _MONEY.search(screen.app.replace(".", " ")):
        return False
    said = item.label or item.name
    if not said:
        return screen.game  # the X of an advert; buying opens Google's own window, which is not the game's
    return bool(re.fullmatch(r"ok(?:ay)?", said, re.I)) and not any(
        _OR_NOT.fullmatch(i.label or i.name) for i in screen.items if i is not item
    )


#: What an advert's window is called by those who make them.
_ADVERT = re.compile(r"/\S*(?:AdActivity|AdUnit|\bads?\b|applovin|ironsource|vungle|mbridge|inmobi|unity3d\.(?:ads|services)|chartboost|interstitial)", re.I)
_CLOSE = re.compile(
    r"(?:close|skip|dismiss|x|\u00d7|\u2715)(?: ?(?:the |this )?(?:ad|advert|video|button|now))?|no,? thanks|"
    r"(?:continue|back|return) to (?:the )?(?:app|game)", re.I,
)
ADVERT_S = 45  # most can be closed within thirty


def closer(screen: Screen) -> Item | None:
    """What closes an advert: named so, or else the small nameless thing in a top corner."""
    wide, tall = screen.size
    for item in screen.items:
        if _CLOSE.fullmatch((item.label or item.name).replace("_", " ").strip()):
            return item
    small = 0.13 * min(wide, tall)
    corner = [
        i for i in screen.items if not (i.label or i.name or i.field)
        and i.box[2] - i.box[0] <= small and i.box[3] - i.box[1] <= small and i.box[1] < 0.15 * tall
        and (i.box[2] > 0.85 * wide or i.box[0] < 0.15 * wide)
    ]
    return max(corner, key=lambda i: i.box[0], default=None)  # on the right first: the left one is often the sound


#: How some games are played, which they say once and then never again.
_KNOWN = {
    "com.eivaagames.RealPool3DFree": (
        "Real Pool 3D: first press the film camera at the bottom left until the table is seen from straight above. "
        "The ball beside the player's name at the top left shows, one after another, the balls that player may hit; green edge: "
        "whose turn it is. With the cue ball in hand a green tick at the bottom right puts it down. `aim` with "
        "`shoot` from the top of the power bar on the right to as far down it as the power needed (a third for a "
        "near ball, half for a far one, all of it for the break)."
    ),
    "com.miniclip.eightballpool": (
        "8 Ball Pool: `aim` with `shoot` from the top of the power bar on the left to as far down it as the power "
        "needed. Its matches are against real people and its rules forbid automated play, so play practice or "
        "offline, and tell them why."
    ),
}


#: Said with each picture of a game. Without it he looked twice after every move.
_PLAYING = (
    "\n(taken after everything stopped moving, so play from it: no need to look again. If it is a "
    "board of tiles to swap, answer with `drag` and 2 or 3 swaps in `moves`, the top one first; "
    "one that no longer fits just slides back. If the game explains itself, read it: its controls are told once.)"
)
#: Swaps in one go. More than this and the last ones are about a board long gone.
MAX_MOVES = 3


class _Reader:
    """The phone's screen reader, kept running for as long as it is being used."""

    JAR = Path(__file__).with_name("android_reader") / "reader.jar"
    THERE = "/data/local/tmp/mikey-reader.jar"
    END = "--mikey-end--"

    def __init__(self, adb: str, serial: str) -> None:
        quiet = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            [adb, "-s", serial, "push", str(self.JAR), self.THERE],
            check=True, capture_output=True, timeout=20, creationflags=quiet,
        )
        self._run = subprocess.Popen(
            [adb, "-s", serial, "shell",
             f"CLASSPATH=/system/framework/uiautomator.jar:{self.THERE} exec app_process / Reader"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=quiet,
        )
        self._said: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        assert self._run.stdout is not None
        for line in self._run.stdout:
            self._said.put(line.decode("utf-8", "replace"))
        self._said.put(None)

    def read(self, ask: str = "look", seconds: float = 20) -> str | None:
        """The screen as text or as a `picture`, or None when the reader has stopped."""
        assert self._run.stdin is not None
        try:
            self._run.stdin.write(f"{ask}\n".encode())
            self._run.stdin.flush()
            lines: list[str] = []
            ends = time.monotonic() + seconds
            while (line := self._said.get(timeout=max(0.1, ends - time.monotonic()))) is not None:
                if line.strip() == self.END:
                    return "".join(lines)
                lines.append(line)
        except (OSError, queue.Empty):
            pass
        self.close()
        return None

    def close(self) -> None:
        self._run.kill()


def as_named(item: Item, args: dict[str, Any]) -> Item:
    """The thing with that number, if it is also called what the model says it is. It once
    gave Eight's number for Seven, twice."""
    said, label = (re.sub(r"[\W_]+", "", str(t)).casefold() for t in (args.get("named", ""), item.label or item.name))
    if said and label and said not in label and label not in said:
        raise PhoneError(
            f"[{args.get('on')}] is '{item.label or item.name}', not '{args['named']}', so nothing was pressed: "
            "find its number on the latest screen"
        )
    return item


class Android:
    def __init__(self, home: Path) -> None:
        self._saved = home / "android-phone.txt"  # where it answers without a cable
        self._seen: Screen | None = None
        self._using = ""
        self._reader: _Reader | None = None
        self._reading = threading.Lock()
        self.app = AppHands()
        self._no_adb = -1e9  # when adb was last found missing
        self._woken = 0.0  # when it was last known to be on and unlocked
        self._zoom = 1.0  # how much bigger the screen is than its picture
        self.picture = b""  # what the last action showed, when there was nothing to read

    # --- the connection ------------------------------------------------------

    def _adb(self, *args: str, seconds: float = 30) -> str:
        adb = find_adb()
        if adb is None:
            raise PhoneError("Android's adb tool is not installed on this computer")
        try:
            done = subprocess.run(
                [adb, *args], capture_output=True, timeout=seconds, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise PhoneError("the Android phone did not answer in time") from exc
        out = done.stdout.decode("utf-8", "replace")
        if done.returncode:
            why = (done.stderr.decode("utf-8", "replace") or out).strip()[:300]
            raise PhoneError(f"the Android phone refused: {why}")
        return out

    def _devices(self) -> dict[str, str]:
        rows = (line.split() for line in self._adb("devices").splitlines()[1:])
        return {r[0]: r[1] for r in rows if len(r) >= 2}

    def serial(self) -> str:
        """The phone to use: the cable first, then the address it was last given."""
        saved = self._saved.read_text("utf-8").strip() if self._saved.is_file() else ""
        found = self._devices()
        if saved and "device" not in found.values():
            self._adb("connect", saved, seconds=15)
            found = self._devices()
        ready = [s for s, state in found.items() if state == "device"]
        if not ready:
            if "unauthorized" in found.values():
                raise PhoneError("unlock the Android phone and tap Allow on its 'Allow USB debugging?' box")
            raise PhoneError("the Android phone is not connected: plug it in, or run `mikey android`")
        real = [s for s in ready if not s.startswith("emulator-")] or ready
        cable = [s for s in real if ":" not in s]
        if len(cable) > 1:
            raise PhoneError("more than one Android phone is plugged in; leave only the one to use")
        return cable[0] if cable else saved if saved in real else real[0]

    def _by_app(self) -> bool:
        """Whether his app there is used instead of adb, which is quicker at pictures but gone once
        the phone restarts, until it has had its cable."""
        if self._using or not self.app.here():
            return False
        if time.monotonic() - self._no_adb > NO_ADB_S:
            try:
                self._using = self.serial()
                return False
            except PhoneError:
                self._no_adb = time.monotonic()
        return True

    def _shell(self, command: str, seconds: float = 30) -> str:
        if self._by_app() and (what := _as_asked(command)) is not None:
            return self.app.ask(what, seconds)
        self._using = self._using or self.serial()
        try:
            return self._adb("-s", self._using, "shell", command, seconds=seconds)
        except PhoneError:
            self._using = ""  # unplugged, or moved to another address: find it again next time
            raise

    def script(self, lines: str) -> str:
        """Commands given on standard input, for what must not be seen on a command line."""
        done = subprocess.run(
            [find_adb() or "adb", "-s", self._using or self.serial(), "shell", "sh"], input=lines.encode(),
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.stdout.decode("utf-8", "replace")

    def about(self) -> str:
        return " ".join(self._shell("getprop ro.product.model; getprop ro.build.version.release").split())

    def unplug(self) -> str:
        """Let the phone answer without its cable, until it restarts. Returns its address."""
        serial = self.serial()
        if ":" in serial:
            return serial
        # Tailscale's address works on any network; the Wi-Fi one only on this one.
        found = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", self._shell("ip -4 addr show"))
        tail = [a for a in found if a.startswith("100.") and 64 <= int(a.split(".")[1]) <= 127]
        near = [a for a in found if not a.startswith("127.")]
        if not (tail or near):
            raise PhoneError("the Android phone is not on Wi-Fi yet")
        address = f"{(tail or near)[0]}:{PORT}"
        self._adb("-s", serial, "tcpip", str(PORT))
        time.sleep(2)
        said = self._adb("connect", address, seconds=20)
        if "connected" not in said:
            raise PhoneError(f"the phone did not answer at {address}: {said.strip()}")
        self._saved.write_text(address, encoding="utf-8")
        return address

    # --- looking -------------------------------------------------------------

    def _quick(self) -> str:
        """The screen from the reader that stays running. "" when it cannot be used."""
        if self._by_app():
            return self.app.ask({"do": "look"})
        with self._reading:
            return self._read_quickly()

    def warm(self) -> None:
        """He is being spoken to from this phone: its reader takes five seconds to start."""
        try:
            self._quick()
        except (PhoneError, OSError):
            pass  # said when it is needed

    def _read_quickly(self) -> str:
        for _ in range(2):  # it stops by itself after two idle minutes, so start it again once
            if self._reader is None:
                self._using = self._using or self.serial()
                try:
                    self._reader = _Reader(find_adb() or "adb", self._using)
                except (OSError, subprocess.SubprocessError):
                    return ""
            if (xml := self._reader.read()) is not None:
                return xml + self._shell(_FRONT)
            self._reader = None
        return ""

    def look(self) -> Screen:
        dump = "/data/local/tmp/mikey.xml"
        # Removed first, so a failed look can never show the screen before it.
        command = f"rm -f {dump}; uiautomator dump {dump} >/dev/null 2>&1; cat {dump} 2>/dev/null; rm -f {dump}; {_FRONT}"
        for left in (4, 3, 2, 1, 0):
            try:
                self._seen = read_screen(self._quick() or self._shell(command))
                if self._seen.app == OWN_APP and left:
                    time.sleep(0.6)  # his own face, about to step aside now that he has work here
                    continue
                return self._seen
            except (PhoneError, ET.ParseError) as exc:
                if not left or (isinstance(exc, PhoneError) and "would not say" not in str(exc)):
                    raise PhoneError(str(exc)) from exc
                time.sleep(1)
        raise AssertionError("unreachable")

    def _photo(self, now: bool = False) -> bytes:
        """The screen once it is still, or `now`. Apps that forbid it, like most banks, come out black."""
        if self._by_app():
            return base64.b64decode(self.app.ask({"do": "picture", "now": now}))
        if self._reader is not None and (said := self._reader.read("picture now" if now else "picture")) and said.strip():
            return base64.b64decode(said.strip())
        self._using = self._using or self.serial()
        done = subprocess.run(
            [find_adb() or "adb", "-s", self._using, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.stdout if done.stdout.startswith(b"\x89PNG") else b""

    def _past_advert(self, screen: Screen) -> str:
        """Close an advert as soon as it lets itself be closed, without anybody thinking about it."""
        game, ends, pressed = screen.app, time.monotonic() + ADVERT_S, 0
        while time.monotonic() < ends and _ADVERT.search(screen.window):
            item = closer(screen)
            if item is not None and pressed < 6:
                self._shell(f"input tap {(item.box[0] + item.box[2]) // 2} {(item.box[1] + item.box[3]) // 2}")
                pressed += 1
            time.sleep(1.5)
            screen = self.look()
            if screen.app != game:  # it opened a shop instead
                self._shell("input keyevent 4")
                time.sleep(1)
                screen = self.look()
                for _ in range(3):
                    if screen.app == game:
                        break
                    self._shell(f"monkey -p {shlex.quote(game)} -c android.intent.category.LAUNCHER 1")
                    time.sleep(2.5)
                    screen = self.look()
        if _ADVERT.search(screen.window):
            return "An advert is in front and does not say how it is closed: find its X, or `back`. Never press what it offers.\n"
        return "(an advert came up and was closed)\n"

    def _shown(self, see: bool = False) -> str:
        screen = self.look()
        advert = self._past_advert(screen) if _ADVERT.search(screen.window) else ""
        screen = self._seen or screen
        # A game may have one line for all of itself ("Game view"), which is nothing to play from.
        self.picture = self._photo() if see or screen.game or not screen.lines else b""
        if not self.picture:
            return advert + screen.text()
        wide, tall = screen.size
        self._zoom = max(1.0, min(wide, tall) / PICTURE_SHORT) if self.picture.startswith(b"\xff\xd8") else 1.0
        wide, tall = round(wide / self._zoom), round(tall / self._zoom)
        return (
            f"{advert}{screen.text()}\n(a picture of it is attached: {wide} wide, {tall} tall, 0,0 at the top left)"
            + (_PLAYING + (f"\n{_KNOWN[screen.app]}" if screen.app in _KNOWN else "") if screen.game else "")
        )

    def _point(self, args: dict[str, Any], screen: Screen, x: str = "x", y: str = "y") -> tuple[int, int]:
        """A point in the picture, as a point on the phone."""
        try:
            across, down = round(int(args[x]) * self._zoom), round(int(args[y]) * self._zoom)
        except (KeyError, TypeError, ValueError):
            raise PhoneError(f"that needs '{x}' and '{y}', a point in the picture") from None
        if not (0 <= across < screen.size[0] and 0 <= down < screen.size[1]):
            raise PhoneError(f"{args[x]},{args[y]} is outside the picture")
        return across, down

    def _at(self, screen: Screen, point: tuple[int, int]) -> Item | None:
        """What is named at a point: the smallest thing around it."""
        around = [i for i in screen.items if i.box[0] <= point[0] < i.box[2] and i.box[1] <= point[1] < i.box[3]]
        return min(around, key=lambda i: (i.box[2] - i.box[0]) * (i.box[3] - i.box[1]), default=None)

    def _item(self, screen: Screen, number: Any) -> Item | None:
        try:
            place = int(number)
        except (TypeError, ValueError):
            return None
        return screen.items[place - 1] if 1 <= place <= len(screen.items) else None

    def judged(self, args: dict[str, Any]) -> dict[str, Any]:
        """The same request, with what it would really press written in, for the policy
        and for the person asked. Whatever the model claimed about that is replaced."""
        action = str(args.get("action", "")).strip().lower()
        plain: dict[str, Any] = {k: args[k] for k in (
            "on", "x", "y", "to_x", "to_y", "target", "text", "replace", "direction",
        ) if k in args}
        if action == "drag" and args.get("moves"):
            return {"action": "drag", "moves": self._moves(args["moves"], self._seen or self.look())}
        if action == "aim":
            screen = self._seen or self.look()
            if not screen.game or _MONEY.search(screen.app.replace(".", " ")):
                raise PhoneError("`aim` is only for games")
            # shortcut: what it presses to shoot is not judged, since nothing in a game is.
            return {"action": "aim", **{k: args[k] for k in ("cue", "balls", "others", "pockets", "shoot") if k in args}}
        if action not in ("tap", "hold", "drag", "enter", "send", "swipe", "type"):
            return {"action": action, **plain}
        screen = self._seen or self.look()
        if screen.app == OWN_APP:
            raise PhoneError("that is my own app, where they approve what I do; go `home` first")
        how = action
        if action == "send":
            how = "enter" if args.get("on") is None and "x" not in args else "drag" if "to_x" in args else "tap"
        if how == "enter":
            box = screen.field
            search = box is not None and re.search(r"search|url|address", f"{box.name} {box.label}", re.I)
            final = not (search and box is not None and len(box.text) <= MAX_SEARCH) or is_final(box, screen.app)
            pressed = "Enter"
        elif how == "drag" or (how in ("tap", "hold") and args.get("on") is None):
            item = self._at(screen, self._point(args, screen))
            playing = screen.game and item is None and not _MONEY.search(screen.app.replace(".", " "))
            final = not playing and is_final(item, screen.app)
            pressed = (item.label or item.name) if item else f"the point {args.get('x')},{args.get('y')}, which has no name"
        elif how in ("tap", "hold"):
            item = self._item(screen, args.get("on"))
            if item is None:
                raise PhoneError(f"there is nothing numbered {args.get('on')} there. {self.look().text()}")
            item = as_named(item, args)
            final = is_final(item, screen.app) and not _harmless(item, screen)
            pressed = item.label or item.name or "an unlabelled button"
        else:
            final, pressed = is_final(Item(" ", "", (0, 0, 0, 0), field=True), screen.app), ""
        if not final:
            return {"action": how, **plain}
        typed = " | ".join(i.text for i in screen.items if i.field and i.text)
        return {
            "action": "send", **plain, "how": how, "presses": pressed, "app": screen.app,
            "typed": typed[:1000], "screen": " / ".join(screen.lines[:6])[:300],
        }

    # --- doing ---------------------------------------------------------------

    def do(self, args: dict[str, Any]) -> str:
        """Carry out a request that `judged` has been over. Returns what the phone then shows."""
        action = str(args.get("how") or args.get("action", "")).lower()
        self._wake()
        if action in ("look", "see"):
            return self._shown(see=action == "see")
        if action == "open":
            did = self._open(str(args.get("target", "")).strip())
        elif action == "aim":
            did = self._aim(args)
        elif action == "drag" and args.get("moves"):
            did = self._play(args["moves"])
        elif action == "drag" or (action in ("tap", "hold") and args.get("on") is None):
            did = self._touch(action, args)
        elif action in ("tap", "hold", "type"):
            did = self._press(action, args)
        elif action == "swipe":
            did = self._swipe(str(args.get("direction", "up")).lower())
        elif action == "notifications":
            self._shell("cmd statusbar expand-notifications")
            did = "opened the notifications"
        elif action in _KEYS:
            if action == "enter":
                self._same(args, None)
            self._shell(f"input keyevent {_KEYS[action]}")
            did = f"pressed {action}"
        else:
            raise PhoneError(f"unknown action '{action}'; use one of {', '.join(ACTIONS[:-1])}")
        time.sleep(0.8 if action == "open" else 0.3)  # then the reader waits for it to settle
        return f"{did}.\n\n{self._shown()}"

    def _wake(self) -> None:
        if time.monotonic() - self._woken < AWAKE_S:
            self._woken = time.monotonic()  # each thing done keeps the screen on
            return
        now = self._shell(_STATE)
        if "mWakefulness=Awake" not in now or "mDreamingLockscreen=true" in now:
            self._shell(_WAKE)
            time.sleep(1)
            now = self._shell(_STATE)
        if "mDreamingLockscreen=true" in now:
            raise PhoneError("the Android phone is locked: ask them to unlock it. Never ask for its PIN")
        self._woken = time.monotonic()

    def _open(self, target: str) -> str:
        if not target:
            raise PhoneError("open needs a 'target': an app or a link")
        if re.match(r"[a-z][\w+.-]*:", target, re.I):
            target = target.replace(" ", "%20")
            if not _LINK.fullmatch(target):
                raise PhoneError("that kind of link is not opened on the phone")
            self._shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(target)}")
            return f"opened {target}"
        listed = self._shell(
            "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        )
        apps = dict(re.findall(r"^\s*([\w.]+)/(\S+)\s*$", listed, re.M))
        said = re.sub(r"^(?:the|my) | app$", "", target.lower().strip())
        package = next((p for p in (target, _PACKAGES.get(said, "")) if p in apps), "")
        if not package:
            near = [p for p in apps if re.sub(r"\W", "", said) in p.lower().replace(".", "")]
            if len(near) != 1:
                raise PhoneError(
                    f"which app is '{target}'? Use its package name as the target: "
                    f"{', '.join(near or sorted(apps))[:4000]}"
                )
            package = near[0]
        self._shell(f"am start -n {shlex.quote(f'{package}/{apps[package]}')}")
        return f"opened {package}"

    def _same(self, args: dict[str, Any], item: Item | None) -> None:
        """Nothing is pressed on a screen other than the one that was judged. Something the
        person agreed to is compared in full; for the rest the window in front is enough."""
        before = self._seen
        if before and before.window and "how" not in args and _front(self._shell(_FRONT)) == before.window:
            return
        now = self.look()
        typed = [i.text for i in now.items if i.field]
        if before is None or before.app != now.app or (item is not None and item not in now.items) or (
            typed != [i.text for i in before.items if i.field]
        ):
            raise PhoneError(f"the screen changed before I pressed anything. {now.text()}")

    def _press(self, action: str, args: dict[str, Any]) -> str:
        before = self._seen
        if before is None:
            raise PhoneError("look first")
        item = self._item(before, args.get("on")) if args.get("on") is not None else before.field
        if item is None:
            raise PhoneError("there is nothing with that number on the screen; look again")
        text = str(args.get("text", "")).translate(_PLAIN)[:MAX_TEXT]
        if action == "type":
            if item.password:
                raise PhoneError("that is a password box: the person types passwords themselves")
            if not item.field:
                raise PhoneError("that is not a text box")
            if not text:
                raise PhoneError("type needs a 'text'")
            if not text.isascii() or not text.isprintable():
                raise PhoneError("only plain English letters can be typed there: no emoji, and write Hindi in English letters")
        self._same(args, item)
        x, y = (item.box[0] + item.box[2]) // 2, (item.box[1] + item.box[3]) // 2
        if action == "hold":
            self._shell(f"input swipe {x} {y} {x} {y} 900")
        elif action == "tap" or not item.focused:
            self._shell(f"input tap {x} {y}")
        what = item.label or item.name or "it"
        if action != "type":
            return f"pressed {what}"
        time.sleep(0.7)
        if args.get("replace") and item.text:
            self._shell("input keyevent 123" + " 67" * min(len(item.text), 300))
        # Android reads %s as a space, so a real "%s" is split between two calls.
        for part in re.split(r"(?<=%)(?=s)", text):
            self._shell(f"input text {shlex.quote(part.replace(' ', '%s'))}")
        return f"typed it into {what}"

    def _moves(self, moves: Any, screen: Screen) -> list[dict[str, int]]:
        """Several drags in one go, which only a game may have: nothing there needs asking."""
        if not screen.game or _MONEY.search(screen.app.replace(".", " ")):
            raise PhoneError("several moves at once are only for games; do one drag at a time")
        plain = []
        for move in moves[:MAX_MOVES] if isinstance(moves, list) else []:
            if not isinstance(move, dict) or self._at(screen, self._point(move, screen)):
                raise PhoneError("each of 'moves' needs x, y, to_x and to_y on the game's board")
            self._point(move, screen, "to_x", "to_y")
            plain.append({k: int(move[k]) for k in ("x", "y", "to_x", "to_y")})
        if not plain:
            raise PhoneError("'moves' is a list of drags, each with x, y, to_x and to_y")
        return plain

    def _play(self, moves: list[dict[str, int]]) -> str:
        did = []
        for n, move in enumerate(moves):
            if n:
                self._photo()  # returns once the board is still
            did.append(self._touch("drag", move))
        return "; then ".join(did)

    def _touch(self, action: str, args: dict[str, Any]) -> str:
        """Press or drag at a point, for screens whose parts have no names."""
        if self._seen is None:
            raise PhoneError("look first")
        x, y = self._point(args, self._seen)
        self._same(args, self._at(self._seen, (x, y)))
        if action == "drag":
            to_x, to_y = self._point(args, self._seen, "to_x", "to_y")
            self._shell(f"input swipe {x} {y} {to_x} {to_y} 250")
            return f"dragged {args['x']},{args['y']} to {args['to_x']},{args['to_y']}"
        self._shell(f"input swipe {x} {y} {x} {y} {900 if action == 'hold' else 60}")
        return f"pressed {args['x']},{args['y']}"

    def _aim(self, args: dict[str, Any]) -> str:
        """Choose the shot and turn the cue until the game's own aim line is on it."""
        if self._seen is None:
            raise PhoneError("look first")
        short, zoom = min(self._seen.size), self._zoom
        try:
            near = (float(args["cue"][0]), float(args["cue"][1]))
            said = {k: [(float(p[0]), float(p[1])) for p in args.get(k) or []] for k in ("balls", "others", "pockets")}
            pull = [(int(p[0]), int(p[1])) for p in args.get("shoot") or []]
        except (KeyError, TypeError, ValueError, IndexError):
            raise PhoneError("aim needs `cue` [x,y], and `balls`, `others` and `pockets` as lists of [x,y]") from None
        if not said["balls"]:
            raise PhoneError("aim needs `balls`: the ones that may be hit now")
        reach = 14.0
        try:
            picture = cue_game.Picture(self._photo())
            centre, radius = cue_game.ball(picture, near, reach)
            found: dict[str, list[cue_game.Point]] = {"balls": [], "others": []}
            for k, into in found.items():
                for p in said[k]:
                    try:
                        at, size = cue_game.ball(picture, p, reach)
                        into.append(at if size < 1.5 * radius else p)  # several touching look like one
                    except cue_game.CannotAim:
                        continue
            if not found["balls"]:
                raise cue_game.CannotAim("there is no ball where you said; give the middle of each, from the latest picture")
            shot = cue_game.choose(centre, found["balls"], found["others"], said["pockets"], radius)
            now = cue_game.line(picture, centre, radius)
            if now is None:
                raise cue_game.CannotAim("no aim line can be seen; use a view from straight above, on your own turn")
            to = cue_game.angle(centre, shot.touch)
            # A finger's way from the ball, on the side with more room, and across from there.
            side = 1 if centre[0] < picture.wide / 2 else -1
            arm = 0.28 * picture.wide
            # Away from the edges, where a finger pulls the phone's own panels in.
            low, high = 0.16 * short / zoom, 0.84 * short / zoom
            x, middle = centre[0] + side * arm, min(max(centre[1], 0.4 * short / zoom), 0.6 * short / zoom)

            def drag(far: float) -> float | None:
                y1, y2 = (min(max(middle + e * side * far / 2, low), high) for e in (-1, 1))
                self._shell("input swipe " + " ".join(str(round(n * zoom)) for n in (x, y1, x, y2)) + " 400")
                time.sleep(0.25)
                seen = cue_game.line(cue_game.Picture(self._photo(now=True)), centre, radius)
                return None if seen is None else cue_game.turn(seen, to)

            off = cue_game.settle(cue_game.turn(now, to), arm, drag)
        except cue_game.CannotAim as exc:
            raise PhoneError(str(exc)) from exc
        if abs(off) > 1.0:
            raise PhoneError(f"the cue would not turn to the shot: {off:.1f} degrees short. Aim with `drag` instead")
        did = f"aimed at {shot}; the line is {abs(off):.2f} degrees off"
        if len(pull) == 2:
            (x, y), (to_x, to_y) = ((round(a * zoom), round(b * zoom)) for a, b in pull)
            self._shell(f"input swipe {x} {y} {to_x} {to_y} 600")
            did += ", and shot"
            if not self._my_turn(picture, (pull[0], pull[1])):
                did += " (the turn has not come back: see whose it is, or whether it is over)"
        return did

    def _my_turn(self, before: cue_game.Picture, bar: tuple[cue_game.Point, cue_game.Point]) -> bool:
        """Wait until the balls lie still and the power bar is back, which is after the other's shot.
        Not when nothing has moved for a while either: the ball is in hand, or it is over."""
        window, ends, quiet, last = self._seen.window if self._seen else "", time.monotonic() + 60, 0, b""
        time.sleep(2)
        while time.monotonic() < ends and quiet < 4:
            if _front(self._shell(_FRONT)) != window:
                return False
            photo = self._photo()
            if not photo:
                return False
            now = cue_game.Picture(photo)
            if cue_game.same(before, now, bar):
                return True
            edge = (0.15 * now.wide, 0.5 * now.tall), (0.85 * now.wide, 0.5 * now.tall)
            quiet = quiet + 1 if last and cue_game.same(cue_game.Picture(last), now, edge) else 0
            last = photo
        return False

    def _swipe(self, direction: str) -> str:
        wide, tall = (self._seen or self.look()).size
        x, y = wide // 2, tall // 2
        ends = {
            "up": (x, tall * 7 // 10, x, tall * 3 // 10), "down": (x, tall * 3 // 10, x, tall * 7 // 10),
            "left": (wide * 8 // 10, y, wide * 2 // 10, y), "right": (wide * 2 // 10, y, wide * 8 // 10, y),
        }.get(direction)
        if ends is None:
            raise PhoneError("swipe needs a 'direction': up, down, left or right")
        self._shell("input swipe " + " ".join(map(str, ends)) + " 350")
        return f"swiped {direction}"
