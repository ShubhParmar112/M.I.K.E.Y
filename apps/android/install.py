"""Puts the app on the phone that is connected with adb, and connects it to this computer."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path

from core.reach.android import Android, PhoneError

APP = "app.mikey"
HANDS = f"{APP}/{APP}.Hands"
DEVICE = "android-app"  # its own name in `mikey devices`, so it can be cut off alone


def tailnet_url() -> str:
    """The address `tailscale serve` gives this computer, or ""."""
    exe = shutil.which("tailscale") or "C:/Program Files/Tailscale/tailscale.exe"
    try:
        said = subprocess.run([exe, "status", "--json", "--peers=false"], capture_output=True, timeout=10, check=True)
        name = str(json.loads(said.stdout)["Self"]["DNSName"]).rstrip(".")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return ""
    return f"https://{name}" if name else ""


def give_brain(phone: Android, model: Path) -> bool:
    """Puts the phone's own small model there. False if it was there already."""
    serial, there = phone.serial(), f"/sdcard/Android/data/{APP}/files/{model.name}"
    size = model.stat().st_size
    if phone._shell(f"stat -c %s {there} 2>/dev/null || true").strip() == str(size):
        return False
    phone._shell(f"mkdir -p {Path(there).parent.as_posix()}")
    phone._adb("-s", serial, "push", str(model), f"{there}.part", seconds=3600)  # a cut-off copy is never taken for the model
    phone._shell(f"mv {there}.part {there}")
    return True


def install(phone: Android, apk: Path, url: str, token: str) -> list[str]:
    """Returns what could not be set by itself, for the person to do."""
    serial = phone.serial()
    # Sent piece by piece, as adb likes to, it counts as still downloading: the home screen
    # shrinks its icon and draws a frame around it.
    phone._adb("-s", serial, "install", "--no-incremental", "-r", "-g", str(apk), seconds=240)
    left = []
    for what, command in (
        ("allow the microphone for Mikey", f"pm grant {APP} android.permission.RECORD_AUDIO"),
        ("let Mikey appear on top of other apps", f"appops set {APP} SYSTEM_ALERT_WINDOW allow"),
        ("let Mikey run in the background", f"dumpsys deviceidle whitelist +{APP}"),
        # Asleep, it cuts him off from the computer.
        ("let Tailscale run in the background", "dumpsys deviceidle whitelist +com.tailscale.ipn"),
        ("choose Mikey as the assistant app", f"cmd role add-role-holder android.app.role.ASSISTANT {APP}"),
    ):
        try:
            phone._shell(command)
        except PhoneError:
            left.append(what)
    # His eyes and fingers when adb is gone, beside any other such service there is.
    try:
        there = phone._shell("settings get secure enabled_accessibility_services").strip()
        every = [s for s in there.split(":") if s and s != "null" and s != HANDS] + [HANDS]
        phone._shell(f"settings put secure enabled_accessibility_services {shlex.quote(':'.join(every))}")
        phone._shell("settings put secure accessibility_enabled 1")
    except PhoneError:
        left.append("switch Mikey on under Settings, Accessibility")
    # Through standard input: a key on a command line can be read by every other program.
    said = phone.script(
        f"am broadcast --receiver-foreground -n {APP}/.PairReceiver "
        f"--es url {shlex.quote(url)} --es token {shlex.quote(token)}\n"
        f"am start -n {APP}/.MainActivity\n"
    )
    if "result=1" not in said:
        raise PhoneError("the app is installed but did not take its key")
    return left
