"""A plugin in a container gets what it was granted and nothing else.

The escape tests run a real container. They need an image with Python that is
already here (`MIKEY_TEST_IMAGE`, default python:3.12-slim) and never download one.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.events.store import EventStore
from core.mcp.client import StdioClient
from core.mcp.manager import MCPManager, _Live
from core.mcp.registry import ServerRegistry
from core.mcp.sandbox import check_image, clean_mount, docker_command
from core.storage.db import Database

IMAGE = os.environ.get("MIKEY_TEST_IMAGE", "python:3.12-slim")
FIXTURES = Path(__file__).parent / "fixtures"


def _image_here() -> bool:
    try:
        return (
            subprocess.run(
                ["docker", "image", "inspect", IMAGE], capture_output=True, timeout=20
            ).returncode == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


needs_docker = pytest.mark.skipif(not _image_here(), reason=f"no Docker, or no {IMAGE} image")


@pytest.fixture
def registry(tmp_path: Path) -> ServerRegistry:
    return ServerRegistry(EventStore(Database(tmp_path / "mcp.db")))


def test_nothing_is_granted_unless_it_is_named() -> None:
    run, stop = docker_command("notes", ("python", "server.py"), image="python:3.12-slim")
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--pull") + 1] == "never"
    assert "--read-only" in run and "--volume" not in run
    assert run[-3:] == ["python:3.12-slim", "python", "server.py"]
    assert stop == ["docker", "kill", run[run.index("--name") + 1]]


def test_a_secret_is_passed_by_name_and_never_by_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "hunter2")
    run, _ = docker_command("x", ("node",), image="node:22-slim", env=("API_KEY",))
    assert "API_KEY" in run and not any("hunter2" in part for part in run)


def test_mikeys_own_folder_cannot_be_shared(tmp_path: Path) -> None:
    home = tmp_path / "you" / ".mikey"
    inner, docs = home / "workspace", tmp_path / "you" / "docs"
    for folder in (inner, docs):
        folder.mkdir(parents=True)
    for folder in (home, inner, tmp_path / "you"):  # itself, inside it, and around it
        with pytest.raises(ValueError, match="own data"):
            clean_mount(str(folder), home)
    assert clean_mount(f"{docs}:rw", home) == f"{docs.resolve()}:rw"
    with pytest.raises(ValueError, match="not a folder"):
        clean_mount(str(docs / "missing"), home)


def test_an_image_name_cannot_smuggle_a_docker_option() -> None:
    check_image("ghcr.io/astral-sh/uv:python3.12-bookworm-slim")
    for bad in ("--privileged", "-v/:/host", "a b", ""):
        with pytest.raises(ValueError):
            check_image(bad)


def test_the_limits_survive_in_the_log(registry: ServerRegistry) -> None:
    registry.add("notes", ["python"], image="python:3.12-slim", network=True, mounts=("/a", "/b:rw"))
    found = registry.get("notes")
    assert found is not None
    assert (found.image, found.network, found.mounts) == ("python:3.12-slim", True, ("/a", "/b:rw"))


def _containers() -> str:
    return subprocess.run(
        ["docker", "ps", "--filter", "name=mikey-probe-", "--format", "{{.Names}}"],
        capture_output=True, text=True,
    ).stdout.strip()


@needs_docker
@pytest.mark.parametrize("granted", [False, True])
async def test_a_hostile_plugin_cannot_get_out(
    registry: ServerRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, granted: bool
) -> None:
    shared, writable = tmp_path / "shared", tmp_path / "writable"
    for folder in (shared, writable):
        folder.mkdir()
        folder.chmod(0o777)
    (shared / "note.txt").write_text("hi", encoding="utf-8")
    monkeypatch.setenv("NAMED_SECRET", "named")
    monkeypatch.setenv("OTHER_SECRET", "other")
    registry.add(
        "probe", ["python", "-I", "/mnt/fixtures/fake_mcp_server.py", "probe", "1"],
        image=IMAGE,
        mounts=(str(FIXTURES), *((str(shared), f"{writable}:rw") if granted else ())),
        env_passthrough=("NAMED_SECRET",) if granted else (),
    )
    manager = MCPManager(registry)
    try:
        await manager.sync()
        assert manager.problems() == {}
        assert _containers()
        outcome = await manager.call("mcp_probe", {"action": "act0", "args": {"path": "."}})
    finally:
        await manager.close()

    assert outcome.tainted and json.loads(outcome.output) == {
        "internet": False, "host": False, "root_disk": False, "docker": False,
        "temp": True, "uid": 1000,
        "read_shared": granted, "write_shared": False, "write_writable": granted,
        "secret_named": "named" if granted else "", "secret_other": "",
    }
    assert not (shared / "planted").exists()
    assert _containers() == ""  # disabling a plugin ends its container, not just the client


@needs_docker
async def test_a_wedged_plugins_container_is_ended_too(
    registry: ServerRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.add(
        "probe", ["python", "-c", "import time; time.sleep(600)"], image=IMAGE
    )
    manager = MCPManager(registry)
    monkeypatch.setattr(StdioClient.start, "__defaults__", (4.0,))
    await manager.sync()
    assert "timed out" in manager.problems()["probe"]
    assert _containers() == ""


async def test_a_plugin_that_failed_before_docker_was_up_tries_again(
    registry: ServerRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.add("probe", ["python"], image=IMAGE)
    manager = MCPManager(registry)
    errors = ["Cannot connect to the Docker daemon", "no such image"]
    tried = []

    async def connect(server) -> None:  # noqa: ANN001
        tried.append(server.name)
        manager._live[server.name] = _Live(
            server, StdioClient(["x"]), [], error=errors[len(tried) - 1]
        )

    monkeypatch.setattr(manager, "_connect", connect)
    for _ in range(4):
        await manager.sync()
    assert len(tried) == 2  # once more after Docker came up; a real failure is not retried
