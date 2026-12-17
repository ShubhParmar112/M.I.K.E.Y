"""Policy & Consent Engine (review M4).

Every side effect passes through `evaluate()`. Decisions are data (rules),
every evaluation is written to the hash-chained audit log. Looking at and changing the
person's own files, apps and websites never asks: they decided that on 2026-12-11. What
keeps it safe is done by the tools instead: the executor refuses keys and system folders
and keeps what it replaces, and nothing typed is sent. Asked about are the things that
cannot be taken back, and running code.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from core.events.schema import now
from core.storage.db import Database


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class ActionRequest:
    tool: str
    args: dict[str, Any]
    turn_id: str
    session_id: str
    tainted: bool = False  # derived from untrusted content (web, ingested docs)
    #: For a plugin call, the server it belongs to as the registry spells it. The
    #: orchestrator resolves it, because the model-facing tool name flattens
    #: punctuation and is not reliably reversible.
    mcp_server: str = ""


@dataclass(frozen=True)
class PolicyResult:
    decision: Decision
    reason: str
    # True when the ALLOW came from a standing session grant rather than the rule
    # table. The caller re-checks these against the action's simulated preview: a
    # grant for "write files this session" must not silently cover an overwrite
    # that destroys existing content (Gen 3: no destructive action without preview).
    via_session_grant: bool = False


# Rule table: action class -> decision.
# Unknown tools are denied — the allowlist is the boundary, not the model's judgment.
RULES: dict[str, Decision] = {
    "fs_read": Decision.ALLOW,
    "fs_list": Decision.ALLOW,
    "fs_write": Decision.ALLOW,
    "run_command": Decision.ASK,
    "web_fetch": Decision.ALLOW,
    "memory_recall": Decision.ALLOW,
    # Remembering writes only to M.I.K.E.Y's own state (no outside effect), so it
    # auto-allows on a clean turn — but a tainted turn escalates it to ASK below,
    # closing the memory-poisoning channel where untrusted content plants a "fact".
    "memory_remember": Decision.ALLOW,
    # Forgetting is destructive and irreversible: always confirm with the user.
    "memory_forget": Decision.ASK,
    # Reads a file into M.I.K.E.Y's own memory. Nothing changes outside it.
    "ingest": Decision.ALLOW,
    # Reach (Gen 3 automation). `git` splits by action below — reading a repository
    # is nothing like pushing one. GitHub is read-only and returns other people's
    # text, so it allows but taints. Opening only puts something on the person's own
    # screen, so it is allowed.
    "git": Decision.ASK,  # the floor; ACTION_RULES relaxes the read actions
    "github": Decision.ALLOW,
    "open": Decision.ALLOW,
}

# Tools whose verdict depends on WHICH operation is being asked for. Without this,
# a single decision would have to cover both `git status` and `git push` — and
# whichever way that went would be wrong: asking for every status read trains
# people to approve without reading, and allowing pushes does not bear thinking
# about. An action not named here is DENIED, so the allowlist stays the boundary.
ACTION_RULES: dict[str, dict[str, Decision]] = {
    "git": {
        "status": Decision.ALLOW,
        "log": Decision.ALLOW,
        "diff": Decision.ALLOW,
        "branches": Decision.ALLOW,
        "unpushed": Decision.ALLOW,
        "commit": Decision.ASK,
        "push": Decision.ASK,
    },
    # `send` is the Enter or the click nobody can take back; core/reach/laptop.py decides
    # which those are, not the model, and refuses banks and passwords outright.
    "screen": {
        **dict.fromkeys(
            ("read", "type", "look", "see", "click", "double", "right", "drag", "scroll", "enter", "escape"),
            Decision.ALLOW,
        ),
        "send": Decision.ASK,
    },
    # The Android phone he uses by himself. `send` is any press that cannot be taken back;
    # core/reach/android.py decides which those are, not the model.
    "android": {
        **dict.fromkeys(
            ("look", "see", "open", "tap", "hold", "drag", "type", "swipe", "back", "home", "enter", "notifications", "aim"),
            Decision.ALLOW,
        ),
        "send": Decision.ASK,
    },
    # Set off only by the person's own words (core/reflex), never by a model: it is
    # not in any brain's tool list. That is what makes ALLOW right here.
    "computer": dict.fromkeys(
        (
            "time", "date", "status", "mute", "unmute", "volume", "volume_up", "volume_down",
            "play_pause", "next_track", "previous_track", "lock", "open_app", "open_site",
            "open_file", "open_all", "youtube", "web_search", "weather", "agenda", "brief", "remind", "timer",
            "reminders", "cancel_reminder",
        ),
        Decision.ALLOW,
    ),
}

# Auto-allowed tools that stay allowed after something untrusted was read. Almost every
# conversation has, once it touched the web, so asking here meant asking every time.
TAINT_SAFE_TOOLS = {
    "memory_recall", "fs_read", "fs_list", "fs_write", "web_fetch", "open", "screen", "git",
    "github", "ingest", "android",
}
#: The one way out those leave: a page that talks the model into putting what it knows in a
#: web address. Addresses people mean are shorter than this after the site's name.
LONG_ADDRESS = 300


def _carries_text_out(req: ActionRequest) -> bool:
    address = str(req.args.get("url") or req.args.get("target") or "")
    return len(address.partition("://")[2].partition("/")[2]) > LONG_ADDRESS


#: What a plugin tool name looks like to this module. Kept as a literal rather
#: than imported from `core.mcp` so the policy engine never depends on the thing
#: it is policing.
MCP_TOOL_PREFIX = "mcp_"


class McpPolicy(Protocol):
    """What the policy engine needs to know about a plugin.

    Declared here, satisfied by `core.mcp.manager.MCPManager`, so the dependency
    points from the plugin layer towards policy and never the other way.
    """

    def decision_for(self, server: str, action: str) -> Decision | None:
        """The verdict a *human* authored for this action, if any."""
        ...

    def is_untrusted(self, server: str) -> bool: ...


def base_decision(tool: str, args: dict[str, Any]) -> Decision | None:
    """The rule-table verdict for an action, before taint and grants are applied.
    None means "no rule" — which the caller turns into a denial."""
    per_action = ACTION_RULES.get(tool)
    if per_action is not None:
        return per_action.get(str(args.get("action", "")).strip().lower())
    return RULES.get(tool)


def mcp_decision(
    tool: str, args: dict[str, Any], mcp: McpPolicy | None, server: str
) -> tuple[Decision, str]:
    """The verdict for a plugin action, and why.

    Three rules, in this order:

    1. **A plugin with no policy source is denied.** A tool call naming a plugin
       when no plugin layer is wired is not a plugin call; it is a model
       inventing a tool name.
    2. **The default is ASK, never ALLOW** (ADR-002 §4). This is a deliberate
       relaxation of the native rule, where an unknown tool is DENIED: a plugin
       got here because a human ran `mikey mcp add`, and that install *is* the
       allowlist act. What it is not is consent to each action, so every action
       with no human-authored rule comes back to the person.
    3. **Untrusted is a ceiling.** A plugin marked untrusted can never reach
       auto-allow, whatever rule exists and whatever the server claims about
       itself. Its own manifest is third-party input and cannot grant its own
       privileges (02 §3).
    """
    if mcp is None:
        return Decision.DENY, f"'{tool}' is not a known tool"
    action = str(args.get("action", "")).strip()
    if not action:
        return Decision.ASK, f"plugin '{server}' was called without an action"
    authored = mcp.decision_for(server, action)
    if mcp.is_untrusted(server):
        if authored is Decision.DENY:
            return Decision.DENY, f"'{server}:{action}' is denied by rule"
        # Clamped, and said plainly: a person who wrote an allow rule and sees
        # a card anyway needs to know which of the two reasons is in force.
        return Decision.ASK, f"plugin '{server}' is untrusted — every action is confirmed"
    if authored is None:
        return Decision.ASK, f"no rule for '{server}:{action}' yet"
    return authored, f"rule for '{server}:{action}'"


class PolicyEngine:
    def __init__(self, db: Database, mcp: McpPolicy | None = None) -> None:
        self._db = db
        # session_id -> set of action signatures granted for the session
        self._session_grants: dict[str, set[str]] = {}
        # Where plugin verdicts come from. None means no plugin layer is wired,
        # and a plugin tool call is then simply an unknown tool.
        self._mcp = mcp

    def evaluate(self, req: ActionRequest) -> PolicyResult:
        if req.tool.startswith(MCP_TOOL_PREFIX):
            base, why = mcp_decision(req.tool, req.args, self._mcp, req.mcp_server)
            via_grant = False
            if base is Decision.ASK and self._signature(req) in self._session_grants.get(
                req.session_id, set()
            ):
                # "Approve for this session" has to work for plugin actions too,
                # or every one of them asks every time and the card becomes
                # something people dismiss without reading. The grant names the
                # action, so it covers `web:navigate` and not `web:click`.
                base, why, via_grant = Decision.ALLOW, "standing session grant", True
            if base is Decision.ALLOW and req.tainted:
                # Same rule as everything else: untrusted input may inform an
                # action but never authorize one.
                base, why, via_grant = (
                    Decision.ASK,
                    "input derived from untrusted content",
                    False,
                )
            result = PolicyResult(base, why, via_session_grant=via_grant)
            self._audit("policy", req, result.decision.value, result.reason)
            return result
        base = base_decision(req.tool, req.args)
        if base is None:
            what = (
                f"'{req.tool}' has no rule for action '{req.args.get('action')}'"
                if req.tool in ACTION_RULES
                else f"tool '{req.tool}' is not in the policy table"
            )
            result = PolicyResult(Decision.DENY, what)
        elif req.tainted and base is Decision.ALLOW and (
            req.tool not in TAINT_SAFE_TOOLS or _carries_text_out(req)
        ):
            # Untrusted content may inform but never authorize (review W4).
            result = PolicyResult(Decision.ASK, "input derived from untrusted content")
        elif base is Decision.ASK and self._signature(req) in self._session_grants.get(
            req.session_id, set()
        ):
            result = PolicyResult(Decision.ALLOW, "standing session grant", via_session_grant=True)
        else:
            result = PolicyResult(base, f"rule for '{req.tool}'")
        self._audit("policy", req, result.decision.value, result.reason)
        return result

    def grant_session(self, req: ActionRequest) -> None:
        self._session_grants.setdefault(req.session_id, set()).add(self._signature(req))
        self._audit("user", req, "session_grant", "user granted for session")

    def record_preview_escalation(self, req: ActionRequest, why: str) -> None:
        """A session grant was withdrawn because the action's preview showed it
        destroys data. Audited, so the escalation is as reconstructable as the
        grant that it overrode."""
        self._audit("policy", req, "ask", f"session grant does not cover a destructive action: {why}")

    def record_auto_denial(self, req: ActionRequest) -> None:
        self._audit("policy", req, "deny", "auto-denied: repeat of user-denied action")

    def record_user_decision(
        self, req: ActionRequest, approved: bool, client: str = "unknown"
    ) -> None:
        """An explicit decision, attributed to the surface that made it.

        The actor is `user:<client>` — `user:cli`, `user:phone`, `user:timeout` —
        because the gateway can now be reached from more than one device, and an
        audit row reading only "user" would be unable to distinguish the person at
        the keyboard from anything else holding the token (E0, docs/06 §2.3).
        """
        self._audit(
            f"user:{client}",
            req,
            "approved" if approved else "denied",
            "explicit user decision",
        )

    @staticmethod
    def _signature(req: ActionRequest) -> str:
        """Grant key: tool name only for run_command would be too broad — include
        the command binary; for fs_write, the workspace-relative directory."""
        if req.tool == "run_command":
            argv = req.args.get("command") or []
            return f"run_command:{argv[0] if argv else '?'}"
        if req.tool in ACTION_RULES or req.tool.startswith(MCP_TOOL_PREFIX):
            # A grant has to name the action too. "Approve git for this session"
            # after reading a status must not quietly cover a push — and the same
            # goes for a plugin: approving `playwright:navigate` once is not
            # consent to `playwright:click` for the rest of the session.
            named = f"{req.tool}:{str(req.args.get('action', '')).strip().lower()}"
            if req.tool in ("android", "screen"):  # "Send" to one person does not cover another, or "Pay"
                named += "".join(f":{req.args.get(k, '')}" for k in ("app", "window", "presses", "screen"))
            return named
        return req.tool

    # ---- hash-chained audit (review §5) ----

    def _audit(self, actor: str, req: ActionRequest, decision: str, reason: str) -> None:
        body: dict[str, Any] = {
            "tool": req.tool,
            "args": req.args,
            "turn_id": req.turn_id,
            "tainted": req.tainted,
        }
        if req.mcp_server:
            # Only present on plugin rows, so a native action's audit payload is
            # byte-identical to what it was before plugins existed.
            body["mcp_server"] = req.mcp_server
        payload = json.dumps(body, ensure_ascii=False, sort_keys=True)
        with self._db.conn as conn:
            row = conn.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = row["hash"] if row else "GENESIS"
            ts = now().isoformat()
            digest = hashlib.sha256(
                "|".join([prev_hash, ts, actor, req.tool, decision, reason, payload]).encode()
            ).hexdigest()
            conn.execute(
                "INSERT INTO audit (ts, actor, action, decision, reason, payload, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, actor, req.tool, decision, reason, payload, prev_hash, digest),
            )

    def verify_audit_chain(self) -> bool:
        return audit_chain_valid(self._db.conn)


def audit_chain_valid(conn: Any) -> bool:
    """Recompute the hash chain over the audit table (any sqlite connection with a
    Row factory). Shared by the policy engine and the backup verifier so the
    integrity check has exactly one implementation."""
    prev = "GENESIS"
    for row in conn.execute("SELECT * FROM audit ORDER BY seq"):
        expected = hashlib.sha256(
            "|".join(
                [
                    prev,
                    row["ts"],
                    row["actor"],
                    row["action"],
                    row["decision"],
                    row["reason"],
                    row["payload"],
                ]
            ).encode()
        ).hexdigest()
        if row["hash"] != expected or row["prev_hash"] != prev:
            return False
        prev = row["hash"]
    return True
