from __future__ import annotations

from core.policy.engine import ActionRequest, Decision, PolicyEngine
from core.storage.db import Database


def _req(tool: str, tainted: bool = False, args: dict | None = None) -> ActionRequest:
    return ActionRequest(
        tool=tool, args=args or {}, turn_id="t1", session_id="s1", tainted=tainted
    )


def test_what_asks_and_what_does_not(db: Database) -> None:
    """Their files, apps and websites never ask, and neither does an earlier web page
    make them. What cannot be taken back, and running code, always does."""
    policy = PolicyEngine(db)
    free = [
        ("fs_read", {"path": "a"}), ("fs_write", {"path": "a"}), ("fs_list", {}), ("ingest", {}),
        ("open", {"target": "https://mail.google.com/mail/u/0/"}), ("memory_recall", {}),
        ("web_fetch", {"url": "https://example.com/a?b=c"}),
        ("screen", {"action": "type"}), ("screen", {"action": "read"}), ("git", {"action": "log"}),
    ]
    for tool, args in free:
        for tainted in (False, True):
            assert policy.evaluate(_req(tool, tainted, args)).decision is Decision.ALLOW, tool
    for tool, args in [
        ("run_command", {}), ("memory_forget", {}), ("screen", {"action": "send"}),
        ("git", {"action": "push"}),
    ]:
        assert policy.evaluate(_req(tool, args=args)).decision is Decision.ASK, tool
    assert policy.evaluate(_req("screen", args={"action": "approve"})).decision is Decision.DENY
    assert policy.evaluate(_req("format_disk")).decision is Decision.DENY


def test_a_page_cannot_carry_text_out_or_plant_a_memory(db: Database) -> None:
    policy = PolicyEngine(db)
    long = "https://example.com/?q=" + "x" * 400
    for tool, args in [
        ("web_fetch", {"url": long}), ("open", {"target": long}), ("memory_remember", {}),
    ]:
        assert policy.evaluate(_req(tool, False, args)).decision is Decision.ALLOW
        assert policy.evaluate(_req(tool, True, args)).decision is Decision.ASK


def test_session_grant_converts_ask_to_allow(db: Database) -> None:
    policy = PolicyEngine(db)
    req = _req("memory_forget")
    assert policy.evaluate(req).decision is Decision.ASK
    policy.grant_session(req)
    assert policy.evaluate(req).decision is Decision.ALLOW
    # grants are per-session
    other = ActionRequest(tool="memory_forget", args={}, turn_id="t2", session_id="s2")
    assert policy.evaluate(other).decision is Decision.ASK


def test_run_command_grant_is_per_binary(db: Database) -> None:
    policy = PolicyEngine(db)
    git = _req("run_command", args={"command": ["git", "status"]})
    policy.grant_session(git)
    assert policy.evaluate(git).decision is Decision.ALLOW
    python = _req("run_command", args={"command": ["python", "-c", "1"]})
    assert policy.evaluate(python).decision is Decision.ASK


def test_audit_chain_verifies_and_detects_tampering(db: Database) -> None:
    policy = PolicyEngine(db)
    for _ in range(3):
        policy.evaluate(_req("fs_read"))
    assert policy.verify_audit_chain() is True
    with db.conn as conn:
        conn.execute("UPDATE audit SET decision = 'deny' WHERE seq = 2")
    assert policy.verify_audit_chain() is False
