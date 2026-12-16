"""Keeps the gateway running with no window, so the phones can reach Mikey whatever happens
to `mikey jarvis`: it starts the gateway, and starts it again when it dies or hangs.

A gateway somebody else runs (an open `mikey jarvis` or `mikey serve`) is left alone, and
taken over from once it is gone. Asked for things by a file appearing, so that nothing here
ever has to end a process by a number that may by now be another program's.
"""

from __future__ import annotations

import http.client
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

from core.config import CONFIG

ROOT = Path(__file__).resolve().parents[1]
#: Failed looks in a row, five seconds apart, before a gateway that is running counts as hung.
HUNG = 8
MOST_WAIT = 60

_home = CONFIG.home
LOCK, STARTED, LOG = _home / "keeper.lock", _home / "gateway.started", _home / "gateway.log"
STOP, RESTART = _home / "keeper.stop", _home / "keeper.restart"


def _lock() -> IO[bytes] | None:
    """Held for as long as a keeper runs. None when there is one already."""
    _home.mkdir(parents=True, exist_ok=True)
    file = open(LOCK, "ab")  # noqa: SIM115 - it is kept open on purpose
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def running() -> bool:
    held = _lock()
    if held is not None:
        held.close()
    return held is None


def up() -> bool:
    # Not httpx: that reads every certificate on the computer first, every five seconds.
    ask = http.client.HTTPConnection("127.0.0.1", CONFIG.port, timeout=4.0)
    try:
        ask.request("GET", "/v1/health")
        return ask.getresponse().status == 200
    except (http.client.HTTPException, OSError):
        return False
    finally:
        ask.close()


def code_is_newer() -> bool:
    """Whether the code has changed since the kept gateway started."""
    if not STARTED.exists():
        return False
    since = STARTED.stat().st_mtime
    return any(
        f.stat().st_mtime > since for d in ("core", "apps") for f in (ROOT / d).rglob("*")
        if f.suffix in (".py", ".cs", ".jar", ".js")
    )


def _start() -> subprocess.Popen[bytes]:
    if LOG.exists():
        LOG.replace(LOG.with_suffix(".old.log"))
    python = Path(sys.executable).with_name("python.exe" if sys.platform == "win32" else "python")
    STARTED.touch()
    with open(LOG, "wb") as log:
        return subprocess.Popen(
            [str(python), "-c", "from apps.cli.main import main; main()", "serve"], cwd=ROOT,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def keep(sleep: Any = time.sleep) -> None:
    held = _lock()
    if held is None:
        return
    child: subprocess.Popen[bytes] | None = None
    failed, wait, next_try, tick = 0, 1, 0, 0
    STOP.unlink(missing_ok=True)
    RESTART.unlink(missing_ok=True)
    try:
        while not STOP.exists():
            if RESTART.exists():
                RESTART.unlink(missing_ok=True)
                if child is not None:
                    child.kill()
                    child.wait()
                next_try, wait = tick, 1
            if child is not None and child.poll() is not None:
                child = None  # it died: try again, less often each time it does
                next_try, wait = max(next_try, tick + wait), min(wait * 2, MOST_WAIT)
            if child is None and tick >= next_try and not up():
                child, failed = _start(), 0
            elif child is not None and tick % 5 == 0:
                failed = 0 if up() else failed + 1
                if not failed:
                    wait = 1
                elif failed >= HUNG:
                    child.kill()
            sleep(1)
            tick += 1
    finally:
        if child is not None:
            child.kill()
        STOP.unlink(missing_ok=True)
        held.close()


def ask(file: Path, done: Any, seconds: float = 60) -> bool:
    """Ask the keeper for something and wait until it is so."""
    file.touch()
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if not file.exists() and done():
            return True
        time.sleep(0.5)
    return False


if __name__ == "__main__":
    keep()
