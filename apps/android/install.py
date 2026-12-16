"""Puts the app on the phone that is connected with adb, and connects it to this computer."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path

from core.reach.android import Android, PhoneError

APP = "app.mikey"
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


def install(phone: Android, apk: Path, url: str, token: str) -> list[str]:
    """Returns what could not be set by itself, for the person to do."""
    serial = phone.serial()
    phone._adb("-s", serial, "install", "-r", "-g", str(apk), seconds=240)
    left = []
    for what, command in (
        ("allow the microphone for Mikey", f"pm grant {APP} android.permission.RECORD_AUDIO"),
        ("let Mikey appear on top of other apps", f"appops set {APP} SYSTEM_ALERT_WINDOW allow"),
        ("let Mikey run in the background", f"dumpsys deviceidle whitelist +{APP}"),
        ("choose Mikey as the assistant app", f"cmd role add-role-holder android.app.role.ASSISTANT {APP}"),
    ):
        try:
            phone._shell(command)
        except PhoneError:
            left.append(what)
    # Through standard input: a key on a command line can be read by every other program.
    said = phone.script(
        f"am broadcast --receiver-foreground -n {APP}/.PairReceiver "
        f"--es url {shlex.quote(url)} --es token {shlex.quote(token)}\n"
        f"am start -n {APP}/.MainActivity\n"
    )
    if "result=1" not in said:
        raise PhoneError("the app is installed but did not take its key")
    return left
