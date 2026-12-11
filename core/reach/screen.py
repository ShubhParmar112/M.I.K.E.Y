"""The window in front: typing into it, and reading what it shows.

Text goes in as a paste, so it works in any app. Two things make that safe enough to do
without asking. It goes into the window that was meant or nowhere, and it never presses
the Enter that sends a message or runs a command: that is `send`, which is asked about
first.

shortcut: Windows only, and an app running as administrator refuses typed keys.
"""

from __future__ import annotations

import ctypes
import re
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from core.reach.computer import _powershell, _windows

#: Enter would run what was typed. Explorer has the Run box.
_RUNS = frozenset(
    "windowsterminal cmd powershell pwsh conhost openconsole wt mintty bash wsl explorer".split()
)
_BROWSERS = frozenset("chrome msedge firefox brave opera".split())
_OWN = re.compile(r"^(?:Mikey\b|M\.I\.K\.E\.Y)")
_ALIASES = {"word": "winword", "powerpoint": "powerpnt", "vscode": "code", "visualstudiocode": "code"}
#: Office opens on a list of templates, so it is asked for an empty document instead.
_PLAIN_EDITORS = frozenset({"notepad", "notepad++"})
OFFICE = {
    "winword": ("Word", "Documents"), "excel": ("Excel", "Workbooks"),
    "powerpnt": ("PowerPoint", "Presentations"),
}

ENTER, CONTROL = 0x0D, 0x11
_UNICODE = 13  # the clipboard format
#: Formats that are handles, not bytes. Windows remakes them from the picture itself.
_DRAWINGS = frozenset({2, 3, 9, 14, *range(0x80, 0x90), *range(0x300, 0x400)})
MAX_TEXT = 20_000


@dataclass(frozen=True)
class Window:
    handle: int
    title: str
    program: str


class _Key(ctypes.Structure):
    _fields_ = [
        ("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t),
    ]


class _Focus(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("flags", wintypes.DWORD),
        *((n, wintypes.HWND) for n in ("active", "focus", "capture", "menu", "move", "caret")),
        ("rect", wintypes.RECT),
    ]


class _Input(ctypes.Structure):
    # The padding brings it to the size of the union Windows expects.
    _fields_ = [("type", wintypes.DWORD), ("key", _Key), ("pad", ctypes.c_ubyte * 8)]


def windows() -> list[Window]:
    """The open windows, front to back."""
    _windows()
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    found: list[Window] = []

    def each(handle: int, _: int) -> bool:
        title = ctypes.create_unicode_buffer(512)
        cloaked = wintypes.DWORD()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(handle, 14, ctypes.byref(cloaked), 4)
        if not user.IsWindowVisible(handle) or cloaked.value or not user.GetWindowTextW(handle, title, 512):
            return True
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        process = kernel.OpenProcess(0x1000, False, pid)
        if process:
            kernel.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size))
            kernel.CloseHandle(process)
        program = Path(name.value).stem.lower()
        if title.value != "Program Manager" and program not in ("textinputhost", "shellexperiencehost"):
            found.append(Window(handle, title.value, program))
        return True

    user.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(each), 0)
    return found


def _squash(app: str) -> str:
    said = re.sub(r"^(?:the |my |microsoft |ms |google )+|\s+app$", "", app.casefold().strip())
    return re.sub(r"[^\w+]", "", said)


def _program(app: str) -> str:
    return _ALIASES.get(_squash(app), _squash(app))


def choose(app: str, open_now: list[Window]) -> Window | None:
    """The window somebody means by `app`, or the one they were last using."""
    others = [w for w in open_now if not (w.program in _BROWSERS and _OWN.match(w.title))]
    squashed = _squash(app)
    if not squashed:
        return next((w for w in others if w.program not in _RUNS and not _OWN.match(w.title)), None)
    program = _program(app)
    if program in OFFICE:
        # Not its sign-in and activation boxes, which belong to the same program.
        name = OFFICE[program][0]
        others = [w for w in others if w.program != program or w.title == name or f" - {name}" in w.title]
    return next((w for w in others if w.program == program), None) or next(
        (w for w in others if squashed in re.sub(r"\W", "", w.title.casefold())), None
    )


def _tap(key: int, *held: int) -> None:
    keys = [(k, 0) for k in (*held, key)]
    keys += [(k, 2) for k, _ in reversed(keys)]
    inputs = (_Input * len(keys))(*(_Input(1, _Key(vk, 0, flags)) for vk, flags in keys))
    if ctypes.windll.user32.SendInput(len(keys), inputs, ctypes.sizeof(_Input)) != len(keys):
        raise OSError("that window does not accept keys from me")


def _in_front() -> int:
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def _ready(window: Window) -> bool:
    """Whether something in the window would take a key. An app that is still starting
    can be in front and drop everything typed."""
    focus = _Focus(size=ctypes.sizeof(_Focus))
    thread = ctypes.windll.user32.GetWindowThreadProcessId(window.handle, None)
    ctypes.windll.user32.GetGUIThreadInfo(thread, ctypes.byref(focus))
    return bool(focus.focus)


def bring_forward(window: Window) -> bool:
    user = ctypes.windll.user32
    if user.IsIconic(window.handle):
        user.ShowWindow(window.handle, 9)
    for _ in range(30):
        if _in_front() == window.handle:
            if _ready(window):
                return True
            time.sleep(0.1)
            continue
        # Windows lets only the program that had the last key press change windows. This
        # key does nothing.
        _tap(0xE8)
        user.SetForegroundWindow(window.handle)
        time.sleep(0.1)
    return False


def _clipboard(put: dict[int, bytes] | None = None) -> dict[int, bytes]:
    """Everything on the clipboard by format, after replacing it with `put` if given."""
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    user.GetClipboardData.restype = kernel.GlobalAlloc.restype = kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalSize.restype = ctypes.c_size_t
    kernel.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    for call in (kernel.GlobalLock, kernel.GlobalUnlock, kernel.GlobalSize):
        call.argtypes = [ctypes.c_void_p]
    user.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    for _ in range(20):
        if user.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError("another app is holding the clipboard")
    try:
        had: dict[int, bytes] = {}
        kind = 0
        while kind := user.EnumClipboardFormats(kind):
            if kind in _DRAWINGS or not (handle := user.GetClipboardData(kind)):
                continue
            if start := kernel.GlobalLock(handle):
                had[kind] = ctypes.string_at(start, kernel.GlobalSize(handle))
                kernel.GlobalUnlock(handle)
        if put is not None:
            user.EmptyClipboard()
            for kind, data in put.items():
                memory = kernel.GlobalAlloc(2, len(data))
                ctypes.memmove(kernel.GlobalLock(memory), data, len(data))
                kernel.GlobalUnlock(memory)
                user.SetClipboardData(kind, memory)
        return had
    finally:
        user.CloseClipboard()


def clean(text: str, program: str) -> str:
    """What to put in. In a terminal a line end would run the line, so there it is a space."""
    text = "".join(c for c in text.replace("\r\n", "\n")[:MAX_TEXT] if c in "\n\t" or ord(c) > 31)
    return " ".join(text.split()) if program in _RUNS else text.replace("\n", "\r\n")


def type_text(window: Window, text: str) -> str:
    """Put text where the cursor is. Returns what went wrong, or "".

    Pasted, not pressed key by key: fast keys come out garbled in Windows 11's Notepad.
    What the person had copied is put back afterwards.
    """
    if not bring_forward(window):
        return f"{window.title} would not come to the front"
    if not ctypes.windll.user32.IsWindowEnabled(window.handle):
        return f"{window.title} has a box open in front of it that has to be answered first"
    had = _clipboard({_UNICODE: clean(text, window.program).encode("utf-16-le") + b"\0\0"})
    try:
        if _in_front() != window.handle:
            return "another window came to the front, so I typed nothing"
        _tap(ord("V"), CONTROL)
        time.sleep(0.6)  # the app fetches it in its own time
    finally:
        _clipboard(had)
    return ""


def is_office(app: str) -> bool:
    return _program(app) in OFFICE


def has_pages(app: str) -> bool:
    """Whether the app starts empty documents, so that nothing old has to be typed into."""
    return is_office(app) or _program(app) in _PLAIN_EDITORS


def is_empty_page(window: Window) -> bool:
    return window.program == "notepad" and window.title.startswith("Untitled")


def empty_page(app: str) -> Window | str:
    """A new, empty document in an app that has them. Text must not land in whatever the
    app had open before, or reopened by itself. Returns what went wrong, or the window."""
    program = _program(app)
    before = {w.title for w in windows() if w.program == program}
    if program in OFFICE:
        name, documents = OFFICE[program]
        _powershell(
            f"try{{$a=[Runtime.InteropServices.Marshal]::GetActiveObject('{name}.Application')}}"
            f"catch{{$a=New-Object -ComObject {name}.Application}};"
            f"$a.Visible=-1;[void]$a.{documents}.Add()"
        )
        if not (window := wait_for(program, lambda w: w.title != OFFICE[program][0] and w.title not in before)):
            return f"{name} did not open an empty document"
        return window
    window = wait_for(program, lambda w: True)
    if window is None:
        return f"{app} did not open"
    if program in _PLAIN_EDITORS:
        if not bring_forward(window):
            return f"{window.title} would not come to the front"
        time.sleep(0.5)
        if _in_front() != window.handle:
            return "another window came to the front"
        _tap(ord("N"), CONTROL)
        if not (window := wait_for(program, lambda w: w.title.startswith(("Untitled", "new ")))):
            return f"{app} did not start a new page"
    return window


def wait_for(app: str, right: Callable[[Window], bool], seconds: float = 20.0) -> Window | None:
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if (window := choose(app, [w for w in windows() if right(w)])) is not None:
            return window
        time.sleep(0.2)
    return None


def press_enter(window: Window) -> str:
    if not bring_forward(window):
        return f"{window.title} would not come to the front"
    _tap(ENTER)
    return ""


_READ = """
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$A=[System.Windows.Automation.AutomationElement];$T=[System.Windows.Automation.TreeScope]
$root=$A::FromHandle([IntPtr][int64]$env:MIKEY_WINDOW)
$has=New-Object System.Windows.Automation.PropertyCondition($A::IsTextPatternAvailableProperty,$true)
$best=''
foreach($try in 1..6){
  foreach($e in $root.FindAll($T::Descendants,$has)){
    if($e.Current.IsPassword -or $e.Current.IsOffscreen){continue}
    try{$t=$e.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(40000)}catch{continue}
    if($t.Length -gt $best.Length){$best=$t}
  }
  # A browser builds its text only once somebody asks, so look again until it stops growing.
  if($best.Trim() -and $best.Length -eq $last){break}
  $last=$best.Length
  Start-Sleep -Milliseconds 400
}
if(-not $best.Trim()){
  $all=New-Object System.Windows.Automation.PropertyCondition($A::IsOffscreenProperty,$false)
  $best=(@($root.FindAll($T::Descendants,$all)|Select-Object -First 600|ForEach-Object{$_.Current.Name}|Where-Object{$_}) -join "`n")
}
[Console]::Write($best)
"""


def read(window: Window) -> str:
    """The text a window shows, asked of the app the way a screen reader does it."""
    text = _powershell(_READ, {"MIKEY_WINDOW": str(window.handle)})
    lines = (" ".join(line.split()) for line in re.split(r"[\r\n\x07\x0b]+", text.replace("\ufffc", "\n")))
    return "\n".join(line for line in lines if line)


