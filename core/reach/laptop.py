"""Every window on this computer, used the way the Android phone is (android.py): read as
text with a number on each thing that can be pressed, or looked at as a picture, and
clicked, scrolled and typed into.

The same rule keeps it safe: a press that cannot be taken back is recognised from the
button, here and not by the model, and is asked about. Some places are never read or
pressed at all, asked or not: banks and money, passwords, Windows' own security, and
Mikey's own page, where he could approve himself. A browser is judged by the addresses of
everything on the page, frames included, and one that gives none is refused.

shortcut: Windows only, and an app running as administrator refuses clicks.
"""

from __future__ import annotations

import base64
import json
import queue
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.reach import screen
from core.reach.android import MAX_SEARCH, Item, PhoneError, Screen, as_named, is_final
from core.reach.computer import _windows
from core.reach.screen import Window

NOW = "On the computer now"
PICTURE_WIDE = 1280
MAX_SHOWN = 8_000
#: The ones with a [number], and so can be asked to press.
_PRESSABLE = frozenset(
    "Button SplitButton Hyperlink MenuItem TabItem ListItem DataItem TreeItem CheckBox RadioButton "
    "ComboBox Edit Slider Spinner Thumb HeaderItem".split()
)
PRESSES = {"click": "click", "double": "double", "right": "right", "drag": "drag", "scroll": "scroll"}
#: What the model may ask of it. `read` and a `type` without `on` are older, in loop.py.
ACTIONS = ("look", "see", "click", "double", "right", "drag", "scroll", "type", "enter", "escape")

_PASSWORDS = (
    r"1password|bitwarden|keepass|lastpass|dashlane|nordpass|proton ?pass|roboform|enpass|keeper|"
    r"password[ -]?(?:manager|vault|safe)|credential manager|authenticator|authy"
)
_SECRET_APP = re.compile(rf"{_PASSWORDS}|windows security|user account control|registry editor|sechealthui|consent\b", re.I)
#: In a web address: passwords, the ones browsers keep included.
_SECRET_SITE = re.compile(
    r"^(?:chrome|edge|brave|opera|about)://?(?:password-manager|settings/(?:passwords|autofill|payments|security)|logins)|"
    r"^https?://(?:passwords\.google\.|(?:[\w-]+\.)*(?:1password|bitwarden|lastpass|dashlane|nordpass|keepersecurity|enpass|roboform)\.)|"
    r"^https?://myaccount\.google\.com/(?:security|signinoptions|.*password)|^https?://pass\.proton\.", re.I,
)
#: In the name of a site: banks, cards, payments and trading.
_MONEY_SITE = re.compile(
    r"bank|(?:^|[.-])(?:sbi|onlinesbi|hdfc\w*|icici\w*|axis\w*|kotak\w*|idfc\w*|pnb\w*|bob\w*|yesonline|rbl\w*|citi\w*|hsbc|"
    r"amex|americanexpress|chase|wellsfargo|paytm\w*|phonepe|paypal|razorpay|payu\w*|ccavenue|billdesk|juspay|cashfree|"
    r"stripe|wise|revolut|venmo|npci|bhim\w*|upi\w*|cred|mobikwik|zerodha|kite|groww|upstox|angelone|dhan|coinbase|binance|"
    r"wazirx|coindcx|robinhood|etrade|pay|payments?|securepay\w*|acs\d*|3ds\w*)(?:[.-]|$)", re.I,
)
_MONEY_APP = re.compile(r"\b(?:bank|banking|paytm|phonepe|paypal|zerodha|groww|upstox|binance|coinbase|quicken|metatrader)\b", re.I)
#: Beside a password box, pressing these signs somebody in, or shows the password.
_SIGNS_IN = re.compile(r"\b(?:sign ?in|log ?in|log ?on|continue|next|submit|unlock|show|reveal|view)\b", re.I)


def _off_limits(window: Window, addresses: list[str], own_port: int) -> str:
    """Why this window is not his to look at or touch, or ""."""
    browser = window.program in screen._BROWSERS
    if _SECRET_APP.search(f"{window.program} {'' if browser else window.title}"):
        return "passwords and security are theirs alone"
    if not browser and window.program != "explorer" and _MONEY_APP.search(f"{window.program} {window.title}"):
        return "banking is theirs alone"
    if browser and not addresses:
        return "I can't tell which page is open there, so I leave it alone"
    for address in addresses:
        parts = urlsplit(address if "://" in address or address.startswith("about:") else f"https://{address}")
        if _SECRET_SITE.search(parts.geturl()) or parts.scheme.endswith("-extension"):
            return "passwords are theirs alone"
        host = parts.hostname or ""
        if parts.scheme in ("http", "https") and _MONEY_SITE.search(host):
            return f"banking and payments are theirs alone ({host})"
        try:
            port = parts.port
        except ValueError:
            port = None
        if port == own_port or (host.endswith(".ts.net") and browser):
            return "that is my own page, where they approve what I do"
    return ""


class _Reader:
    """WindowReader.cs, kept running inside PowerShell, which is on every Windows."""

    def __init__(self) -> None:
        source = Path(__file__).with_name("WindowReader.cs")
        self._run = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"Add-Type -Path '{str(source).replace(chr(39), chr(39) * 2)}' -ReferencedAssemblies "
             "UIAutomationClient,UIAutomationTypes,WindowsBase,System.Drawing,System.Web.Extensions;"
             "[Mikey.WindowReader]::Run()"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._said: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        assert self._run.stdout is not None
        for line in self._run.stdout:
            self._said.put(line)
        self._said.put(b"")

    def ask(self, line: str) -> dict[str, Any] | None:
        """The answer, or None when it has stopped or hangs on a window that does not answer."""
        assert self._run.stdin is not None
        try:
            self._run.stdin.write(f"{line}\n".encode())
            self._run.stdin.flush()
            if said := self._said.get(timeout=30):
                answer: dict[str, Any] = json.loads(said)
                return answer
        except (OSError, queue.Empty, ValueError):
            pass
        self._run.kill()
        return None


def read_window(window: Window, found: dict[str, Any]) -> tuple[Screen, list[str]]:
    """What a window shows, and the addresses of the pages in it."""
    lines: list[str] = []
    items: list[Item] = []
    addresses: list[str] = []
    for kind, name, code, left, top, right, bottom, secret, focused, enabled, value, fixed, on, hint in found["parts"]:
        name, box = " ".join((name or hint).split()), (left, top, right, bottom)
        if kind == "Document" and value:
            addresses.append(value)
        elif kind == "Edit" and window.program in screen._BROWSERS and re.search(r"address", name, re.I) and value:
            addresses.append(value)
        field = kind == "Edit" or (kind in ("Document", "ComboBox") and bool(value or kind == "ComboBox") and not fixed
                                   and "://" not in value)
        if (kind in _PRESSABLE or (kind == "Document" and field)) and enabled:
            items.append(Item(name[:160], "" if code.isdigit() else code[:40], box, field or secret, secret, focused, value[:1000]))
            more = " (password box, contents hidden)" if secret else " (text box)" if field else ""
            if field and not secret and value:
                more += f": {' '.join(value.split())[:200]}"
            if on >= 0:
                more += (" (off)", " (on)", " (partly on)")[on]
            lines.append(f"[{len(items)}] {name[:160] or code or 'unlabelled button'}{more}")
        elif kind == "Text" and name and not any(
            name in i.label and i.box[0] <= left and i.box[1] <= top and right <= i.box[2] and bottom <= i.box[3]
            for i in items[-3:]
        ):
            lines.append(name[:400])
    left, top, right, bottom = found["box"]
    return Screen(
        f"{window.program}: {window.title}", tuple(lines), tuple(items), (right - left, bottom - top),
        f"{window.handle}",
    ), addresses


class Laptop:
    def __init__(self, own_port: int) -> None:
        self._own_port = own_port
        self._reader: _Reader | None = None
        self._window: Window | None = None
        self._seen: Screen | None = None  # the one the model was last shown: its numbers mean this
        self._theirs: set[int] | None = None  # windows open before this request
        self._corner = (0, 0)
        self._zoom = 1.0
        self.picture = b""

    def begin(self) -> None:
        """A new request: what is open now is theirs, and what comes up later was opened for it."""
        try:
            self._theirs = {w.handle for w in screen.windows()}
        except (OSError, RuntimeError):  # not Windows
            self._theirs = None

    # --- looking -------------------------------------------------------------

    def _ask(self, line: str) -> dict[str, Any]:
        _windows()
        for _ in range(2):
            self._reader = self._reader or _Reader()
            if (answer := self._reader.ask(line)) is not None:
                if answer.get("wrong"):
                    raise PhoneError(str(answer["wrong"]))
                return answer
            self._reader = None
        raise PhoneError("Windows would not say what is on the screen")

    def _choose(self, app: str) -> Window:
        open_now = screen.windows()
        if not app and self._window is not None:
            last = next((w for w in open_now if w.handle == self._window.handle), None)
            if last is not None:
                return last
        found = screen.choose(app, open_now)
        if found is None:
            raise PhoneError(f"no window for '{app or 'that'}' is open; `open` it first")
        return found

    def look(self, app: str = "") -> Screen:
        """The window in front, if it is one he may use."""
        window = self._choose(app)
        if why := _off_limits(window, ["-"], self._own_port):  # before it is even read
            raise PhoneError(f"I stay out of {window.title}: {why}")
        if not screen.bring_forward(window):
            raise PhoneError(f"{window.title} would not come to the front")
        found = self._ask(f"look {window.handle}")
        seen, addresses = read_window(window, found)
        if why := _off_limits(window, addresses, self._own_port):
            self._seen = None
            raise PhoneError(f"I stay out of {window.title}: {why}")
        self._window, self._corner = window, (found["box"][0], found["box"][1])
        return seen

    def guard(self, window: Window) -> None:
        """Raises when this is a window he must not read or type into."""
        seen = self.look_at(window)
        if any(i.password and i.focused for i in seen.items):
            raise PhoneError("that is a password box: they type passwords themselves")

    def look_at(self, window: Window) -> Screen:
        self._window = window
        return self.look()

    def _shown(self, see: bool = False, app: str = "") -> str:
        seen = self._seen = self.look(app)
        assert self._window is not None
        text = "\n".join(seen.lines)
        if len(text) > MAX_SHOWN:
            text = text[:MAX_SHOWN] + "\n(more: scroll, or `read` the whole text)"
        ours = self._theirs is not None and self._window.handle not in self._theirs
        said = f"{NOW} ({seen.app}){' [opened for this request]' if ours else ''}:\n{text or '(nothing to read: it draws its own window)'}"
        self.picture = b""
        if see or len(seen.lines) < 4:
            shot = self._ask(f"picture {self._window.handle} {PICTURE_WIDE}")
            self.picture = base64.b64decode(shot["picture"])
            self._zoom = seen.size[0] / shot["wide"]
            said += f"\n(a picture of it is attached: {shot['wide']} wide, {shot['tall']} tall, 0,0 at the top left)"
        return said

    # --- judging -------------------------------------------------------------

    def _item(self, seen: Screen, number: Any) -> Item:
        try:
            place = int(number)
        except (TypeError, ValueError):
            place = 0
        if not 1 <= place <= len(seen.items):
            raise PhoneError(f"there is nothing numbered {number} there; `look` again")
        return seen.items[place - 1]

    def _point(self, args: dict[str, Any], seen: Screen, x: str = "x", y: str = "y") -> tuple[int, int]:
        try:
            across, down = round(int(args[x]) * self._zoom), round(int(args[y]) * self._zoom)
        except (KeyError, TypeError, ValueError):
            raise PhoneError(f"that needs `on`, or '{x}' and '{y}', a point in the picture") from None
        if not (0 <= across < seen.size[0] and 0 <= down < seen.size[1]):
            raise PhoneError(f"{args[x]},{args[y]} is outside the picture")
        return self._corner[0] + across, self._corner[1] + down

    def _meant(self, args: dict[str, Any], seen: Screen) -> tuple[Item | None, tuple[int, int]]:
        """What would be pressed, and where."""
        if args.get("on") is not None:
            item = self._item(seen, args["on"])
            return item, ((item.box[0] + item.box[2]) // 2, (item.box[1] + item.box[3]) // 2)
        x, y = self._point(args, seen)
        around = [i for i in seen.items if i.box[0] <= x < i.box[2] and i.box[1] <= y < i.box[3]]
        return min(around, key=lambda i: (i.box[2] - i.box[0]) * (i.box[3] - i.box[1]), default=None), (x, y)

    def judged(self, args: dict[str, Any]) -> dict[str, Any]:
        """The same request, with what it would really press written in, for the policy and
        for the person asked. Whatever the model claimed about that is replaced."""
        action = str(args.get("action", "")).strip().lower()
        plain: dict[str, Any] = {k: args[k] for k in (
            "app", "on", "x", "y", "to_x", "to_y", "text", "replace", "direction", "existing",
        ) if k in args}
        if action in ("look", "see", "read", "scroll", "escape") or (action == "type" and args.get("on") is None):
            return {"action": action, **plain}
        how = action
        if action == "send":
            how = "enter" if args.get("on") is None and "x" not in args else "click"
        if how not in ACTIONS:
            return {"action": action, **plain}  # which the policy does not know, and refuses
        app = str(args.get("app", ""))
        seen = self._seen
        if seen is None or (app and str(self._choose(app).handle) != seen.window):
            seen = self._seen = self.look(app)
            if how != "enter":
                self._seen = None
                raise PhoneError("`look` at that window first: the numbers were for another one")
        locked = any(i.password for i in seen.items)
        if how == "enter":
            box = seen.field
            search = box is not None and re.search(r"search|find|url|address", f"{box.name} {box.label}", re.I)
            final = not (search and box is not None and len(box.text) <= MAX_SEARCH)
            pressed = "Enter"
            if locked and not search:
                raise PhoneError("there is a password box there: signing in is theirs to do")
        else:
            item, (x, y) = self._meant(args, seen)
            if item is not None and args.get("on") is not None:
                item = as_named(item, args)
            pressed = (item.label or item.name) if item else f"the point {args.get('x')},{args.get('y')}, which has no name"
            if item is not None and (
                "••" in item.label or (locked and not item.field and _SIGNS_IN.search(f"{item.label} {item.name}"))
            ):
                raise PhoneError("signing in, and anything with a password in it, is theirs to do")
            # In a folder a second click can start a program, and a drag moves files.
            final = is_final(item, "") or (how in ("double", "drag") and seen.app.startswith("explorer"))
            if how == "drag":
                onto, _ = self._meant({"x": args.get("to_x"), "y": args.get("to_y")}, seen)
                final = final or (onto is not None and is_final(onto, ""))
            if how == "type":
                final = False
        if not final:
            return {"action": how, **plain}
        typed = " | ".join(i.text for i in seen.items if i.field and i.text and "address" not in i.label.lower())
        return {
            "action": "send", **plain, "how": how, "presses": pressed or "an unlabelled button", "window": seen.app,
            "typed": typed[:1000],
        }

    # --- doing ---------------------------------------------------------------

    def do(self, args: dict[str, Any]) -> str:
        """Carry out a request that `judged` has been over. Returns what the window then shows."""
        how = str(args.get("how") or args.get("action", "")).lower()
        app = str(args.get("app", ""))
        if how in ("look", "see"):
            return self._shown(see=how == "see", app=app)
        before = self._seen
        if how in ("scroll", "escape") or before is None:
            if how not in ("scroll", "escape"):
                raise PhoneError("look first")
            before = self.look(app)
        else:
            self._same(before, args)
        assert self._window is not None
        handle = self._window.handle
        if how == "escape":
            screen._tap(0x1B)
            did = "pressed Escape"
        elif how == "enter":
            screen._tap(screen.ENTER)
            did = "pressed Enter"
        elif how == "scroll":
            direction = str(args.get("direction", "down")).lower()
            if direction not in ("up", "down"):
                raise PhoneError("scroll needs a 'direction': up or down")
            if args.get("on") is not None or "x" in args:
                _, (x, y) = self._meant(args, before)
            else:
                x, y = self._corner[0] + before.size[0] // 2, self._corner[1] + before.size[1] // 2
            self._ask(f"press {handle} {direction} {x} {y} 0 0")
            did = f"scrolled {direction}"
        else:
            item, (x, y) = self._meant(args, before)
            what = (item.label or item.name if item else "") or "it"
            if how == "type":
                did = self._type(item, (x, y), args)
            else:
                to_x, to_y = self._point(args, before, "to_x", "to_y") if how == "drag" else (0, 0)
                self._ask(f"press {handle} {how} {x} {y} {to_x} {to_y}")
                did = f"{'dragged' if how == 'drag' else f'{how}ed'.replace('doubleed', 'double-clicked').replace('righted', 'right-clicked')} {what}"
        time.sleep(0.6)
        # What was pressed may have opened a new window, and then that is the one to look at.
        open_now = screen.windows()
        front = next((w for w in open_now if w.handle == screen._in_front()), None)
        if front is not None and front.handle != handle and front.program == self._window.program and (
            self._theirs is None or front.handle not in self._theirs
        ):
            self._window = front
        elif all(w.handle != handle for w in open_now):  # and not on to whatever was behind it
            self._seen = self._window = None
            self.picture = b""
            return f"{did}. That window is closed now."
        try:
            return f"{did}.\n\n{self._shown()}"
        except PhoneError as exc:  # it was pressed; what came up is off limits, or gone
            self._seen = None
            self.picture = b""
            return f"{did}. {exc}"

    def _type(self, item: Item | None, at: tuple[int, int], args: dict[str, Any]) -> str:
        text = str(args.get("text", ""))
        if item is None or not item.field:
            raise PhoneError("that is not a text box")
        if item.password:
            raise PhoneError("that is a password box: they type passwords themselves")
        if not text:
            raise PhoneError("type needs a 'text'")
        assert self._window is not None
        self._ask(f"press {self._window.handle} click {at[0]} {at[1]} 0 0")
        if args.get("replace"):
            time.sleep(0.2)
            screen._tap(ord("A"), screen.CONTROL)
        if wrong := screen.type_text(self._window, text):
            raise PhoneError(wrong)
        return f"typed it into {item.label or item.name or 'it'}"

    def _same(self, before: Screen, args: dict[str, Any]) -> None:
        """Nothing is pressed in a window other than the one that was judged: the page can
        have changed, and now be a bank. Looking again also judges that."""
        item = self._item(before, args["on"]) if args.get("on") is not None else None
        now = self.look()

        def there(one: Item) -> bool:
            return any((i.label, i.name, i.box, i.field, i.password) ==
                       (one.label, one.name, one.box, one.field, one.password) for i in now.items)

        changed = now.window != before.window or (item is not None and not there(item))
        if "how" in args:  # they agreed to exactly this
            changed = changed or now.app != before.app or (
                [i.text for i in now.items if i.field] != [i.text for i in before.items if i.field]
            )
        elif item is None and "x" in args:
            changed = changed or now.app != before.app
        if changed:
            self._seen = None
            raise PhoneError("the window changed before I pressed anything; `look` again")
