from __future__ import annotations

from pathlib import Path

import pytest

from core.policy.engine import RULES, Decision
from core.storage.db import Database


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "test.db")


@pytest.fixture
def writes_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    """Writing a file no longer asks. Its effect is easy to see, so the tests about how
    approval cards behave still use it, with the old rule."""
    monkeypatch.setitem(RULES, "fs_write", Decision.ASK)
