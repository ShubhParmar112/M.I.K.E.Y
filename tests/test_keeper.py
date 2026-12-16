"""The background keeper: the gateway is there, and comes back."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps import keeper


class Child:
    def __init__(self) -> None:
        self.dead = False

    def poll(self) -> int | None:
        return 1 if self.dead else None

    def kill(self) -> None:
        self.dead = True

    def wait(self) -> None: ...


@pytest.fixture
def kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    it: dict[str, Any] = {"children": [], "elsewhere": False, "hung": False}
    monkeypatch.setattr(keeper, "_home", tmp_path)
    for name in ("LOCK", "STARTED", "LOG", "STOP", "RESTART"):
        monkeypatch.setattr(keeper, name, tmp_path / name)

    def start() -> Child:
        it["children"].append(Child())
        return it["children"][-1]

    def up() -> bool:
        alive = bool(it["children"]) and not it["children"][-1].dead
        return it["elsewhere"] or (alive and not it["hung"])

    monkeypatch.setattr(keeper, "_start", start)
    monkeypatch.setattr(keeper, "up", up)
    return it


def _run(script: dict[int, Any], until: int) -> None:
    """Run the keeper, doing what `script` says at each second."""
    now = {"t": 0}

    def sleep(_: float) -> None:
        now["t"] += 1
        script.get(now["t"], lambda: None)()
        if now["t"] >= until:
            keeper.STOP.touch()

    keeper.keep(sleep)


def test_a_gateway_that_dies_comes_back_and_stopping_ends_it(kept: dict[str, Any]) -> None:
    _run({5: lambda: kept["children"][0].kill()}, until=20)
    assert len(kept["children"]) == 2
    assert kept["children"][1].dead and not keeper.STOP.exists()  # no orphan once stopped


def test_one_that_keeps_dying_is_tried_less_and_less_often(kept: dict[str, Any]) -> None:
    _run({t: lambda: kept["children"] and kept["children"][-1].kill() for t in range(1, 121)}, until=120)
    assert 4 <= len(kept["children"]) <= 10


def test_a_hung_one_is_replaced(kept: dict[str, Any]) -> None:
    _run({10: lambda: kept.update(hung=True), 70: lambda: kept.update(hung=False)}, until=90)
    assert len(kept["children"]) >= 2 and kept["children"][0].dead


def test_somebody_elses_gateway_is_left_alone_until_it_is_gone(kept: dict[str, Any]) -> None:
    kept["elsewhere"] = True
    _run({30: lambda: kept.update(elsewhere=False), 29: lambda: kept.update(before=len(kept["children"]))}, until=40)
    assert kept["before"] == 0 and len(kept["children"]) == 1


def test_asked_to_restart_it_does(kept: dict[str, Any]) -> None:
    _run({10: lambda: keeper.RESTART.touch()}, until=20)
    assert len(kept["children"]) == 2 and not keeper.RESTART.exists()


def test_there_is_only_ever_one_keeper(kept: dict[str, Any]) -> None:
    assert not keeper.running()
    held = keeper._lock()
    assert held is not None and keeper.running()
    keeper.keep(lambda _: pytest.fail("a second one ran"))
    held.close()
    assert not keeper.running() and kept["children"] == []
