"""This computer: its apps, its sound, its state.

Reached only through `core/reflex`, which acts on the person's own words. There is
no tool for any of it, so nothing M.I.K.E.Y reads can press a key here.

shortcut: Windows only; add a branch per function if M.I.K.E.Y moves to another OS.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

#: Virtual-key codes of the media keys found on a keyboard.
MUTE, VOLUME_DOWN, VOLUME_UP = 0xAD, 0xAE, 0xAF
NEXT_TRACK, PREVIOUS_TRACK, PLAY_PAUSE = 0xB0, 0xB1, 0xB3
#: Windows moves the volume this many percent per key press.
VOLUME_STEP = 2

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_APPS_FOR_S = 600.0
_apps: tuple[float, dict[str, str]] = (0.0, {})

#: Words too general to name an app: "open the file" is not a request for File Explorer.
_GENERIC = frozenset("file files folder project link url page document it that this app".split())
_ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code"}


class Unsupported(RuntimeError):
    """This is not Windows."""


def _windows() -> None:
    if sys.platform != "win32":
        raise Unsupported("I can only do that on Windows")


def _powershell(script: str, env: dict[str, str] | None = None, timeout: float = 30) -> str:
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script],
        capture_output=True, timeout=timeout, creationflags=_NO_WINDOW,
        env={**os.environ, **(env or {})},
    )
    return done.stdout.decode("utf-8", "replace")


def installed_apps() -> dict[str, str]:
    """Everything in the Start menu, as {name: launch id}.

    Windows takes seconds to answer, so an old list is used while a new one is fetched.
    """
    global _apps
    if sys.platform != "win32":
        return {}
    if not _apps[1]:
        _read_apps()
    elif time.monotonic() - _apps[0] > _APPS_FOR_S:
        _apps = (time.monotonic(), _apps[1])
        threading.Thread(target=_read_apps, daemon=True).start()
    return _apps[1]


def _read_apps() -> None:
    global _apps
    try:
        found = json.loads(_powershell("Get-StartApps | ConvertTo-Json -Compress") or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    rows = found if isinstance(found, list) else [found]
    _apps = (time.monotonic(), {r["Name"]: r["AppID"] for r in rows})


def find_app(wanted: str, apps: dict[str, str], *, exact: bool = False) -> str | None:
    """The installed app somebody means by `wanted`, or None."""
    wanted = re.sub(r"^(?:the|my|an?)\s+", "", wanted.casefold().strip(" .!?"))
    wanted = _ALIASES.get(wanted, wanted)
    words = set(re.findall(r"[\w.+#]+", wanted))
    if not words or words <= _GENERIC:
        return None
    squashed = re.sub(r"\W", "", wanted)
    matches = []
    for name in apps:
        low = name.casefold()
        if "uninstall" in low:
            continue
        if low == wanted:
            return name
        if exact:
            continue
        if words <= set(re.findall(r"[\w.+#]+", low)) or (
            len(squashed) > 3 and re.sub(r"\W", "", low).startswith(squashed)
        ):
            matches.append(name)
    return min(matches, key=lambda n: (len(n), n), default=None)


def launch(app_id: str) -> None:
    _windows()
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])


def press(key: int, times: int = 1) -> None:
    _windows()
    for _ in range(times):
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, 2, 0)


def set_volume(percent: int) -> None:
    """All the way down, then up to the level: there is no key for "40%"."""
    press(VOLUME_DOWN, 100 // VOLUME_STEP)
    press(VOLUME_UP, max(0, min(100, percent)) // VOLUME_STEP)


def lock() -> None:
    _windows()
    ctypes.windll.user32.LockWorkStation()


class _Power(ctypes.Structure):
    _fields_ = [
        ("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
        ("saver", ctypes.c_ubyte), ("left", ctypes.c_ulong), ("full", ctypes.c_ulong),
    ]


class _Memory(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_ulong), ("load", ctypes.c_ulong),
        *((n, ctypes.c_ulonglong) for n in ("tp", "ap", "tf", "af", "tv", "av", "ev")),
    ]


def battery() -> tuple[int, bool] | None:
    """(percent, plugged in), or None on a computer without one."""
    _windows()
    power = _Power()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power))
    return None if power.percent > 100 else (power.percent, power.ac == 1)


def memory_used() -> int:
    """Percent of memory in use."""
    _windows()
    memory = _Memory(size=ctypes.sizeof(_Memory))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    return int(memory.load)


def disk_free_gb() -> int:
    return shutil.disk_usage(Path.home()).free // 10**9


def notify(title: str, text: str) -> None:
    """A Windows notification, for when no M.I.K.E.Y window is in front.

    The text goes in by environment variable: it can be anything, and in the
    script itself it would be code.
    """
    if sys.platform != "win32":
        return
    _powershell(
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
        "$n.ShowBalloonTip(10000,$env:MIKEY_TITLE,$env:MIKEY_TEXT,'None');"
        "Start-Sleep 8;$n.Dispose()",
        {"MIKEY_TITLE": title[:60], "MIKEY_TEXT": text[:250]},
    )
