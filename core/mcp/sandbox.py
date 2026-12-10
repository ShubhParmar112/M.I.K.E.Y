"""Running a plugin inside a Docker container instead of as you.

A plugin is third-party code. In a container it starts with nothing: no network,
no files of yours, no capabilities, a read-only disk and a bounded share of the
machine. What it does get is named by the person who installed it.

What this does not stop: a plugin given the network can reach anything this
computer can, the local network included, and can send away whatever you
mount into it. Docker Desktop's own VM is the outer wall.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath

from core.events.schema import ulid

#: Which image runs a command nobody named an image for.
IMAGES = {
    "npx": "node:22-slim",
    "node": "node:22-slim",
    "uvx": "ghcr.io/astral-sh/uv:python3.12-bookworm-slim",
    "python": "python:3.12-slim",
    "python3": "python:3.12-slim",
}
#: These download the plugin every time it starts, so without a network they cannot.
DOWNLOADERS = frozenset({"npx", "uvx"})

_IMAGE = re.compile(r"^[A-Za-z0-9][\w./:@-]*$")


def clean_mount(raw: str, private: Path) -> str:
    """Check a folder to share, as `PATH` or `PATH:rw`; returns it resolved.

    `private` is M.I.K.E.Y's own folder. A plugin that could read it would hold the
    gateway token and the whole log, so nothing containing it can be shared.
    """
    path, mode = (raw[:-3], ":rw") if raw.endswith(":rw") else (raw, "")
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"not a folder: {folder}")
    private = private.resolve()
    if folder == private or folder in private.parents or private in folder.parents:
        raise ValueError(f"{folder} holds M.I.K.E.Y's own data, so a plugin cannot have it")
    if ":" in str(folder)[len(folder.drive):]:
        raise ValueError(f"Docker cannot share a folder with ':' in its name: {folder}")
    return f"{folder}{mode}"


def check_image(image: str) -> None:
    """An image starting with '-' would be read by Docker as an option."""
    if not _IMAGE.match(image):
        raise ValueError(f"not an image name: {image}")


def inside(mount: str) -> str:
    """Where a shared folder appears inside the container."""
    return "/mnt/" + PurePath(mount.removesuffix(":rw")).name


def docker_command(
    name: str,
    command: tuple[str, ...],
    *,
    image: str,
    network: bool = False,
    mounts: tuple[str, ...] = (),
    env: tuple[str, ...] = (),
) -> tuple[list[str], list[str]]:
    """(the command that runs a plugin, the command that ends it)."""
    container = f"mikey-{name}-{ulid().lower()}"
    run = [
        "docker", "run", "--rm", "--interactive", "--init", "--name", container,
        # The image was fetched at install, where it could be seen. Never mid-turn.
        "--pull", "never",
        "--network", "bridge" if network else "none",
        "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
        "--user", "1000:1000", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--memory", "1g", "--memory-swap", "1g", "--cpus", "2", "--pids-limit", "256",
        "--env", "HOME=/tmp",
    ]
    for key in env:
        run += ["--env", key]  # by name: the value never appears in a process list
    for mount in mounts:
        host = mount.removesuffix(":rw")
        run += ["--volume", f"{host}:{inside(mount)}:{'rw' if mount.endswith(':rw') else 'ro'}"]
    return [*run, image, *command], ["docker", "kill", container]
