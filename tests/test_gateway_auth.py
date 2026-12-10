"""Who may reach the gateway, and whether the log says who knocked (E0).

The failure these guard against is specific. `POST /v1/approvals/{id}` approves
destructive actions and used to take no credential — which was survivable only
because the gateway bound to 127.0.0.1 and nothing else could reach it. The
moment it binds wider for a phone, an unauthenticated approval endpoint means
anything on the network can approve a `git push`, and the audit chain would
record the approval while being unable to name who gave it (docs/06 §2.3).
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from core.config import Config
from core.events.schema import EventType
from core.events.store import EventStore
from core.gateway.auth import (
    FailureThrottle,
    client_label,
    default_origins,
    ensure_token,
    origin_allowed,
    pair_url,
    parse_bearer,
    read_token,
    reachable_host,
    redact_health,
    token_ok,
)
from core.storage.db import Database


@pytest.fixture
def config(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Config:  # noqa: ANN001
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    monkeypatch.setenv("MIKEY_VECTORS", "0")
    monkeypatch.setenv("MIKEY_PROACTIVE", "0")  # no background watcher in a test
    return Config()


def _app_and_token(config: Config):  # noqa: ANN202
    from core.gateway.app import create_app

    app = create_app(config)  # mints the token on first start
    token = read_token(config)
    assert token is not None
    return app, token


def _events(config: Config) -> EventStore:
    return EventStore(Database(config.db_path))


# --- the default has not changed ---------------------------------------------


def test_the_gateway_still_binds_to_localhost_by_default(config: Config) -> None:
    """E0 adds a credential; it does not expose anything. A plain `mikey serve`
    must behave exactly as it did before, or the phase has a side effect."""
    assert config.bind == "127.0.0.1"
    assert config.bound_wide is False


def test_binding_elsewhere_is_what_marks_it_exposed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIKEY_BIND", "0.0.0.0")
    assert Config().bound_wide is True


# --- the token ---------------------------------------------------------------


def test_a_token_is_minted_once_and_then_reused(config: Config) -> None:
    first, created = ensure_token(config)
    assert created is True
    second, created_again = ensure_token(config)
    assert second == first
    assert created_again is False


def test_minting_a_token_is_itself_an_event(config: Config) -> None:
    """A token appearing — or reappearing after someone deleted the file — is a
    security event, so it belongs in the log and not only on disk."""
    _app_and_token(config)
    kinds = [e.type for e in _events(config).recent(limit=50)]
    assert EventType.AUTH_TOKEN_CREATED.value in kinds


def test_a_missing_token_on_either_side_is_a_failure_not_a_free_pass() -> None:
    """An unreadable or deleted token file must lock the gateway, never open it."""
    assert token_ok(None, "secret") is False
    assert token_ok("secret", None) is False
    assert token_ok(None, None) is False
    assert token_ok("", "") is False
    assert token_ok("secret", "secret") is True
    assert token_ok("secret", "secrez") is False


def test_bearer_parsing_accepts_only_the_bearer_scheme() -> None:
    assert parse_bearer("Bearer abc") == "abc"
    assert parse_bearer("bearer abc") == "abc"
    assert parse_bearer("Basic abc") is None
    assert parse_bearer("abc") is None
    assert parse_bearer("Bearer   ") is None
    assert parse_bearer(None) is None


# --- enforcement -------------------------------------------------------------


def test_a_protected_route_refuses_a_request_with_no_token(config: Config) -> None:
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.get("/v1/events")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


def test_a_protected_route_refuses_the_wrong_token(config: Config) -> None:
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.get("/v1/events", headers={"Authorization": "Bearer not-the-token"})
    assert resp.status_code == 401


def test_the_right_token_gets_through(config: Config) -> None:
    app, token = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.get("/v1/events", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_the_approval_endpoint_is_not_reachable_without_the_token(config: Config) -> None:
    """The specific hole E0 closes. A 404 here would mean the request was
    authorized and merely named an approval that does not exist — which is the
    difference between 'you cannot ask' and 'nothing was pending'."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.post("/v1/approvals/whatever", json={"approved": True})
    assert resp.status_code == 401


def test_an_endpoint_added_later_is_protected_by_default(config: Config) -> None:
    """Auth is middleware rather than a per-route dependency precisely so that a
    route nobody remembered to decorate is refused instead of public."""
    app, _ = _app_and_token(config)

    @app.get("/v1/something-new")
    async def _new() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as client:
        assert client.get("/v1/something-new").status_code == 401


# --- what a refusal leaves behind -------------------------------------------


def test_a_refused_request_is_written_to_the_log(config: Config) -> None:
    """`mikey events` is where you find out something is trying the door."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        client.get("/v1/events")

    failures = _events(config).recent(types=[EventType.AUTH_FAILURE.value], limit=10)
    assert len(failures) == 1
    assert failures[0].payload["path"] == "/v1/events"
    assert failures[0].payload["reason"] == "no token"


def test_a_bad_token_is_recorded_differently_from_a_missing_one(config: Config) -> None:
    """A device of yours with a stale token and something guessing are different
    problems, and the log should not flatten them into one."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        client.get("/v1/events", headers={"Authorization": "Bearer wrong"})

    failures = _events(config).recent(types=[EventType.AUTH_FAILURE.value], limit=10)
    assert failures[0].payload["reason"] == "bad token"


def test_a_flood_of_refusals_cannot_fill_the_log(config: Config) -> None:
    """The log is the source of truth and append-only, so writing one event per
    rejected request would hand anyone on the network a way to grow it without
    limit. The throttle coalesces instead, and nothing is lost: the event says
    how many attempts it stands for."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        for _ in range(25):
            client.get("/v1/events")

    failures = _events(config).recent(types=[EventType.AUTH_FAILURE.value], limit=50)
    assert len(failures) == 1
    assert failures[0].payload["attempts"] == 1
    # The suppressed ones are counted and reported on the next event through.
    throttle = FailureThrottle(window_s=10.0)
    assert throttle.record("1.2.3.4", 0.0) == 1
    assert throttle.record("1.2.3.4", 1.0) is None
    assert throttle.record("1.2.3.4", 2.0) is None
    assert throttle.record("1.2.3.4", 100.0) == 3  # itself plus the two it swallowed


def test_the_throttle_counts_each_peer_separately() -> None:
    throttle = FailureThrottle(window_s=10.0)
    assert throttle.record("1.1.1.1", 0.0) == 1
    assert throttle.record("2.2.2.2", 0.0) == 1


# --- health stays open, and says almost nothing ------------------------------


def test_health_answers_without_a_token_because_the_cli_needs_it_to(config: Config) -> None:
    """`_server_running()` and the stale-build warning both run before anything
    holds a token, so this endpoint has to work unauthenticated."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.get("/v1/health")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["authenticated"] is False


def test_an_anonymous_caller_learns_nothing_about_the_setup(config: Config) -> None:
    """Which provider is primary, what has been spent, which providers are
    sidelined and whether the audit chain verifies all describe the person's
    machine. An open endpoint should not narrate it."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        body = client.get("/v1/health").json()
    for leak in ("provider", "model", "spend", "today", "sidelined", "audit_chain_valid", "bind"):
        assert leak not in body, leak


def test_an_authenticated_caller_gets_the_whole_picture(config: Config) -> None:
    app, token = _app_and_token(config)
    with TestClient(app) as client:
        body = client.get("/v1/health", headers={"Authorization": f"Bearer {token}"}).json()
    assert body["authenticated"] is True
    for present in ("provider", "spend", "today", "audit_chain_valid", "bind", "bound_wide"):
        assert present in body, present


def test_a_refused_health_check_is_not_logged_as_an_attack(config: Config) -> None:
    """It is a public endpoint; a request to it has not been refused, so it is not
    a failure and must not raise the sentinel's suspicions."""
    app, _ = _app_and_token(config)
    with TestClient(app) as client:
        client.get("/v1/health")
    assert _events(config).recent(types=[EventType.AUTH_FAILURE.value], limit=10) == []


def test_redaction_keeps_only_what_the_cli_checks() -> None:
    assert redact_health({"spend": 1}, "abc123") == {
        "ok": True,
        "build": "abc123",
        "authenticated": False,
    }


# --- browser origins ---------------------------------------------------------


def test_a_native_client_sends_no_origin_and_is_governed_by_the_token_alone() -> None:
    assert origin_allowed(None, default_origins(43110)) is True


def test_loopback_pages_are_allowed() -> None:
    allowed = default_origins(43110)
    assert origin_allowed("http://localhost:43110", allowed) is True
    assert origin_allowed("http://127.0.0.1:43110", allowed) is True


def test_a_page_we_do_not_know_is_refused_even_with_a_token(config: Config) -> None:
    """Defence in depth: a token should not be enough for a hostile page, and a
    403 here is cheap to enforce and free to keep."""
    app, token = _app_and_token(config)
    with TestClient(app) as client:
        resp = client.get(
            "/v1/events",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "http://evil.example.com",
            },
        )
    assert resp.status_code == 403


def test_a_sandboxed_page_reporting_a_null_origin_is_still_a_page() -> None:
    """`Origin: null` comes from a sandboxed iframe or a file:// document. That is
    a browser, and not one of ours — so it is refused rather than treated like a
    native client that sent no header at all."""
    assert origin_allowed("null", default_origins(43110)) is False


def test_extra_origins_can_be_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIKEY_ALLOWED_ORIGINS", "http://phone.local:8080")
    origins = Config().browser_origins()
    assert origin_allowed("http://phone.local:8080", origins) is True
    assert origin_allowed("http://other.local:8080", origins) is False


# --- who approved it ---------------------------------------------------------


def test_a_resolution_carries_the_client_that_made_it() -> None:
    from core.orchestrator.loop import ApprovalRegistry

    async def go() -> tuple[bool, str, str]:
        registry = ApprovalRegistry()
        fut = registry.create("a1")
        assert registry.resolve("a1", True, "once", "phone") is True
        return await fut

    assert asyncio.run(go()) == (True, "once", "phone")


def test_an_approval_names_its_client_in_the_audit_chain(db: Database) -> None:
    """The point of the whole phase: an audit row reading only "user" cannot
    distinguish the person at the keyboard from anything else holding the token."""
    from core.policy.engine import ActionRequest, PolicyEngine

    policy = PolicyEngine(db)
    req = ActionRequest(tool="fs_write", args={"path": "a"}, turn_id="t1", session_id="s1")
    policy.record_user_decision(req, True, client="phone")

    rows = list(db.conn.execute("SELECT actor, decision FROM audit ORDER BY seq"))
    assert rows[-1]["actor"] == "user:phone"
    assert rows[-1]["decision"] == "approved"
    # And the chain still verifies with the new actor shape in it.
    assert policy.verify_audit_chain() is True


def test_an_unanswered_card_is_denied_without_blaming_anyone(db: Database) -> None:
    """A timeout is a denial, and it is recorded as a timeout rather than
    attributed to a person who was not there."""
    from core.policy.engine import ActionRequest, PolicyEngine

    policy = PolicyEngine(db)
    req = ActionRequest(tool="fs_write", args={"path": "a"}, turn_id="t1", session_id="s1")
    policy.record_user_decision(req, False, client="timeout")

    rows = list(db.conn.execute("SELECT actor, decision FROM audit ORDER BY seq"))
    assert rows[-1]["actor"] == "user:timeout"
    assert rows[-1]["decision"] == "denied"


def test_a_client_label_cannot_forge_structure_in_the_actor_field() -> None:
    """It lands in the audit chain's actor column, so a caller must not be able to
    smuggle a colon or whitespace in and make `user:<label>` read as something
    else."""
    assert client_label("phone") == "phone"
    assert client_label("evil:admin") == "eviladmin"
    assert client_label("two words") == "twowords"
    assert client_label(None) == "unknown"
    assert client_label("   ") == "unknown"
    assert client_label("!!!") == "unknown"
    assert len(client_label("x" * 500)) == 32


# --- pairing -----------------------------------------------------------------


def test_the_pairing_url_keeps_the_token_out_of_server_logs() -> None:
    """The fragment is never sent to the server, so pairing leaves the credential
    out of access logs, proxy history, and the Referer of anything the page later
    loads. A query string would be in all three."""
    url = pair_url("http://192.168.1.20:43110", "sekrit")
    assert url == "http://192.168.1.20:43110/#t=sekrit"
    assert "?" not in url


def test_a_concrete_bind_address_is_used_as_given() -> None:
    assert reachable_host("192.168.1.20") == "192.168.1.20"
    assert reachable_host("127.0.0.1") == "127.0.0.1"


def test_binding_to_every_interface_resolves_to_something_typeable() -> None:
    """`0.0.0.0` is not an address another device can use, so pairing has to
    resolve it to the one this machine is actually reachable on."""
    host = reachable_host("0.0.0.0")  # noqa: S104
    assert host != "0.0.0.0"  # noqa: S104
    assert host.count(".") == 3
