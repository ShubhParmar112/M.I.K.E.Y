"""Session Gateway — the only API surface. Every client (CLI today; TUI, web,
mobile later) speaks these endpoints and nothing else (architecture 02 §12).

Binds to localhost by default, and requires a bearer token however it is bound
(E0, docs/06 §3) — the interface it listens on used to *be* the security model,
which stopped working the moment a phone needed to reach it. See
`core/gateway/auth.py` for why that matters more than it sounds.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.config import CONFIG, Config, available_cloud_providers
from core.gateway.auth import (
    CLIENT_HEADER,
    PUBLIC_PATHS,
    PUBLIC_PREFIX,
    FailureThrottle,
    client_label,
    ensure_token,
    origin_allowed,
    parse_bearer,
    redact_health,
    same_origin,
    token_ok,
)
from core.gateway.devices import DeviceRegistry
from core.gateway.push import Push
from core.cost.governor import CostGovernor
from core.events.schema import Event, EventType, Provenance, Tier
from core.events.store import EventStore
from core.executor_client import ExecutorClient
from core.ingest.files import FileIngestor
from core.memory.store import MemoryStore
from core.models.fake_adapter import FakeAdapter
from core.models.gateway import ModelAdapter, ModelGateway
from core.mcp.manager import MCPManager
from core.mcp.registry import ServerRegistry
from core.missions.runner import MissionRunner
from core.missions.store import MissionStore
from core.orchestrator.tools import TOOLS
from core.orchestrator.critic import Critic
from core.orchestrator.loop import ApprovalRegistry, Orchestrator, stream_event_json
from core.policy.engine import PolicyEngine
from core.proactive.nudge import NudgeStore
from core.proactive.watch import Sentinel
from core.reach.projects import ProjectRegistry
from core.storage.db import Database
from core.reach.computer import installed_apps, notify
from core.reflex.reflex import Reflex
from core.trace.store import TraceStore


WEB_DIR = Path(__file__).resolve().parents[2] / "apps" / "web"
#: The page shows text other people wrote, next to a token that can approve actions.
#: Nothing but our own files may run in it, and nothing may be sent anywhere else.
WEB_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; manifest-src 'self'; media-src 'self' blob: data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


def _make_adapter(config: Config, provider: str | None = None) -> ModelAdapter:
    """Build the adapter for `provider` (default: the configured one). The
    override lets tooling — e.g. `mikey reasoning-eval --against ollama` — build a
    second provider's adapter to shadow-compare, without touching config."""
    provider = provider or config.provider
    if provider == "anthropic":
        from core.models.anthropic_adapter import AnthropicAdapter

        return AnthropicAdapter(config.anthropic_model)
    if provider == "claude":
        from core.models.claude_adapter import ClaudeAdapter

        return ClaudeAdapter(config.claude_model)
    if provider == "groq":
        from core.models.groq_adapter import GroqAdapter

        return GroqAdapter(
            config.groq_model,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
        )
    if provider == "cerebras":
        from core.models.cerebras_adapter import CerebrasAdapter

        return CerebrasAdapter(
            config.cerebras_model,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
        )
    if provider == "gemini":
        from core.models.gemini_adapter import GeminiAdapter

        return GeminiAdapter(
            config.gemini_model,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
        )
    if provider == "ollama":
        from core.models.ollama_adapter import OllamaAdapter

        return OllamaAdapter(
            config.ollama_base_url,
            config.ollama_model,
            temperature=config.temperature,
            num_predict=config.max_output_tokens,
            num_ctx=config.ollama_num_ctx,
        )
    return FakeAdapter()


def _make_fallbacks(config: Config) -> list[ModelAdapter]:
    """An ordered failover chain: every OTHER cloud provider whose key is present,
    in preference order, then the local model last for offline coverage — e.g.
    groq → cerebras → gemini → ollama.

    The shape matters more than the order. With one cloud key, running out of its
    daily allowance means every answer for the rest of the day comes from a 3B
    local model, which is the difference between an assistant and a toy; that is
    what actually happened here on a Monday evening. Each additional free tier is
    an independent daily allowance, and they run out under different conditions
    (Groq counts tokens per day, Gemini counts requests, Cerebras limits requests
    per minute), so the chain degrades in steps rather than off a cliff.
    """
    chain: list[ModelAdapter] = []
    for provider in available_cloud_providers():
        if provider != config.provider:
            chain.append(_make_adapter(config, provider))
    # The local model is the last link, and only behind a cloud primary: it costs
    # nothing and works offline, which is exactly what a safety net should be — and
    # exactly what it should not be asked to do while any cloud model can answer.
    if config.local_fallback and config.provider != "ollama":
        from core.models.ollama_adapter import OllamaAdapter

        chain.append(
            OllamaAdapter(
                config.ollama_base_url,
                config.fallback_ollama_model,
                temperature=config.temperature,
                num_predict=config.max_output_tokens,
                num_ctx=config.ollama_num_ctx,
            )
        )
    return chain


def _make_routes(config: Config) -> dict[str, ModelAdapter]:
    """Pin the configured brains to the local model (sovereignty S2). Config lists
    brain names (conversation, memory, critic, ...); we resolve each to its
    capability — the key RoutingMeta carries — so the gateway serves it locally,
    with cloud fallback preserved. Empty unless MIKEY_LOCAL_BRAINS is set."""
    if not config.local_brains:
        return {}
    from core.models.ollama_adapter import OllamaAdapter
    from core.orchestrator.brains import BRAINS

    local = OllamaAdapter(
        config.ollama_base_url,
        config.ollama_model,
        temperature=config.temperature,
        num_predict=config.max_output_tokens,
        num_ctx=config.ollama_num_ctx,
    )
    routes: dict[str, ModelAdapter] = {}
    for name in config.local_brains:
        brain = BRAINS.get(name)
        if brain is not None:
            routes[brain.capability] = local
    return routes


def _make_governor(config: Config, events: EventStore) -> CostGovernor:
    """The monthly budget, backed by the event log as its ledger (Gen 3)."""
    return CostGovernor(
        events, config.monthly_budget_usd, config.device_id, config.daily_token_cap
    )


def _make_gateway(
    config: Config,
    adapter: ModelAdapter | None = None,
    events: EventStore | None = None,
) -> ModelGateway:
    """The one place a real gateway is assembled — used by the server and the CLI
    planner alike, so both honor the same primary/fallback chain, S2 routes, and
    monthly budget. Pass `events` so the calls are billed to the shared ledger;
    without it the gateway runs ungoverned (tests, one-off tooling)."""
    governor = _make_governor(config, events) if events is not None else None
    if adapter is not None:
        return ModelGateway(adapter, governor=governor)
    return ModelGateway(
        _make_adapter(config),
        fallbacks=_make_fallbacks(config),
        routes=_make_routes(config),
        governor=governor,
    )


def build_id() -> str:
    """Short git hash of the running code, so a stale gateway is identifiable."""
    try:
        root = Path(__file__).resolve().parents[2]
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


class TurnRequest(BaseModel):
    session_id: str = "default"
    input: str
    #: The language this turn was SPOKEN in, when a voice surface heard it. The
    #: written answer stays in the configured written language either way; this
    #: only asks for a spoken rendering alongside it. Empty = typed, or spoken in
    #: the written language, so there is nothing extra to produce.
    spoken_language: str = ""
    #: Where the person is: "phone" (the iPhone, so `open` acts there), "android" or "".
    surface: str = Field(default="", pattern="^(|phone|android)$")


class VoiceState(BaseModel):
    """What the voice session is doing, for a screen to show. `heard` starts a new
    exchange; the rest adds to the one in progress."""

    state: str = Field(pattern="^(off|asleep|listening|hearing|thinking|speaking)$")
    heard: str | None = Field(default=None, max_length=2000)
    said: str | None = Field(default=None, max_length=4000)
    tool: str | None = Field(default=None, max_length=200)  # a step that is starting
    ok: bool | None = None  # how the last step went
    answer: dict[str, Any] | None = None  # what to know before believing it


class SayRequest(BaseModel):
    """A finished answer, as the `final` event carried it, to be spoken."""

    text: str = Field(min_length=1, max_length=8000)
    spoken: str | None = Field(default=None, max_length=8000)
    spoken_language: str = Field(default="", max_length=8)
    tier: str = "T1"


MAX_RECORDING_BYTES = 10 * 2**20  # a minute of phone audio is well under 1 MB


class VoiceLevel(BaseModel):
    level: float = Field(ge=0, le=1)


class VoiceWords(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class VoicePress(BaseModel):
    what: str = Field(pattern="^(talk|stop)$")


class ApprovalDecision(BaseModel):
    approved: bool
    scope: str = "once"  # "once" | "session"


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscription(BaseModel):
    endpoint: str
    keys: PushKeys


class IngestRequest(BaseModel):
    path: str


class RecallRequest(BaseModel):
    q: str
    k: int = 6


class ForgetRequest(BaseModel):
    event_id: str
    reason: str = "user request"


class NudgeDecision(BaseModel):
    # Every request body here is declared at module level: this file uses
    # `from __future__ import annotations`, so a handler's annotations are strings resolved against module globals. A model
    # defined in a local scope is invisible there, and FastAPI silently falls back
    # to reading the parameter off the query string — which is how the first live
    # POST to this endpoint failed with "field required".
    outcome: str = "shown"  # "shown" | "dismissed"
    how: str = "chat"


def create_app(config: Config = CONFIG, adapter: ModelAdapter | None = None) -> FastAPI:
    config.ensure_dirs()
    db = Database(config.db_path)
    events = EventStore(db)
    embedder = None
    if config.local_vectors:
        from core.models.embeddings import OllamaEmbedder

        embedder = OllamaEmbedder(config.ollama_base_url, config.embed_model)
    memory = MemoryStore(db, events, embedder)
    ingestor = FileIngestor(memory, config.device_id)
    traces = TraceStore(db)
    # Plugins (E1). The manager is also the policy engine's source of plugin
    # verdicts — the dependency points from plugins towards policy, never back.
    mcp_registry = ServerRegistry(events, config.device_id)
    mcp = MCPManager(
        mcp_registry,
        token_budget=config.tool_schema_budget,
        native_tools=TOOLS,
    )
    policy = PolicyEngine(db, mcp=mcp)
    approvals = ApprovalRegistry()
    executor = ExecutorClient(config.workspace, home=Path.home())
    # A caller-supplied adapter (tests) runs solo; the real server gets the
    # cloud→local hybrid + any per-brain S2 routes so a rate limit or dropped
    # connection isn't fatal and localized brains are served locally.
    gateway = _make_gateway(config, adapter, events)
    projects = ProjectRegistry(events, config.device_id)
    reflex = Reflex(config, events)
    orch = Orchestrator(
        config, memory, traces, policy, gateway, executor, approvals,
        critic=Critic(gateway), projects=projects, mcp=mcp, reflex=reflex,
    )

    # Proactivity (Gen 4): the gateway is the only thing that is always running, so
    # it is the only thing that can notice something while nobody is watching.
    nudges = NudgeStore(events, config.device_id)
    missions = MissionStore(events, config.device_id)
    sentinel = Sentinel(
        config, events, nudges, _make_governor(config, events), missions, policy
    )

    app = FastAPI(title="M.I.K.E.Y Gateway", version="0.1.0")
    app.state.policy = policy
    build = build_id()

    # --- access control (E0) -------------------------------------------------
    token, token_created = ensure_token(config)
    devices = DeviceRegistry(events, config.device_id)
    push = Push(config.home, config.push_subject)

    def still_paired(client: str) -> bool:
        """A phone revoked since it subscribed hears nothing more."""
        name = client.removeprefix("device:")
        return name == client or name in {d.name for d in devices.devices()}

    approvals.on_create = lambda: push.announce(still_paired)
    ingest_lock = threading.Lock()
    origins = config.browser_origins()
    throttle = FailureThrottle()
    if token_created:
        events.append(
            Event(
                type=EventType.AUTH_TOKEN_CREATED.value,
                device=config.device_id,
                provenance=Provenance(source="gateway"),
                payload={"path": str(config.token_path)},
            )
        )

    def _record_failure(request: Request, reason: str) -> None:
        """Write a rejected request to the log — throttled, because the log is the
        source of truth and a tight loop of bad requests must not be able to fill
        it. A flood reads as one event saying "47 attempts", not as 47 events."""
        peer = request.client.host if request.client else "?"
        attempts = throttle.record(peer, time.monotonic())
        if attempts is None:
            return
        try:
            events.append(
                Event(
                    type=EventType.AUTH_FAILURE.value,
                    device=config.device_id,
                    provenance=Provenance(source="gateway"),
                    payload={
                        "reason": reason,
                        "path": request.url.path,
                        "peer": peer,
                        "origin": request.headers.get("origin") or "",
                        "client": client_label(request.headers.get(CLIENT_HEADER)),
                        "attempts": attempts,
                    },
                )
            )
        except Exception:  # noqa: BLE001 — a failed write must not mask the 401
            pass

    @app.middleware("http")
    async def authenticate(
        request: Request, call_next: Callable[[Request], Awaitable[Any]]
    ) -> Any:
        """Applied as middleware rather than per-route on purpose: a route added
        later is authenticated by default, instead of being public until someone
        remembers to decorate it."""
        origin = request.headers.get("origin")
        if not origin_allowed(origin, origins) and not same_origin(
            origin, request.headers.get("host")
        ):
            _record_failure(request, "origin not allowed")
            return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        presented = parse_bearer(request.headers.get("authorization"))
        local = token_ok(presented, token)
        # A device is named by its token, never by the header it chose to send.
        device = None if local else devices.match(presented)
        authenticated = local or device is not None
        request.state.authenticated = authenticated
        request.state.client = (
            f"device:{device}" if device
            else client_label(request.headers.get(CLIENT_HEADER)) if local
            else "unauthenticated"
        )
        path = request.url.path
        if path == "/" or path.startswith(PUBLIC_PREFIX):
            page = await call_next(request)
            page.headers.update(WEB_HEADERS)
            return page
        if not authenticated and path not in PUBLIC_PATHS:
            _record_failure(request, "no token" if presented is None else "bad token")
            return JSONResponse(
                {"detail": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)

    @app.get("/")
    async def web() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/app", StaticFiles(directory=WEB_DIR), name="web")

    @app.post("/v1/turns")
    async def run_turn(req: TurnRequest) -> StreamingResponse:
        async def sse() -> Any:
            async for ev in orch.run_turn(
                req.session_id, req.input, spoken_language=req.spoken_language,
                surface=req.surface,
            ):
                yield f"data: {stream_event_json(ev)}\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream")

    @app.get("/v1/approvals")
    async def list_approvals() -> dict[str, Any]:
        """Cards waiting for a person, whichever surface started the work."""
        return {"approvals": approvals.pending()}

    @app.post("/v1/approvals/{approval_id}")
    async def decide(
        approval_id: str, decision: ApprovalDecision, request: Request
    ) -> dict[str, bool]:
        # Which client decided travels with the decision into the audit chain. An
        # approval that cannot name who gave it is the gap E0 exists to close:
        # "approved" with no actor is indistinguishable from "approved by someone
        # on the WiFi".
        ok = approvals.resolve(
            approval_id, decision.approved, decision.scope, request.state.client
        )
        if not ok:
            raise HTTPException(404, "no such pending approval")
        return {"ok": True}

    @app.get("/v1/push/key")
    async def push_key() -> dict[str, str]:
        """The key a browser needs to subscribe; public by nature, behind the token anyway."""
        return {"key": push.public_key()}

    @app.post("/v1/push/subscriptions")
    async def push_subscribe(sub: PushSubscription, request: Request) -> dict[str, bool]:
        try:
            push.subscribe(sub.endpoint, sub.keys.p256dh, sub.keys.auth, request.state.client)
        except ValueError as exc:
            raise HTTPException(422, f"not a usable push subscription: {exc}") from exc
        return {"ok": True}

    @app.get("/v1/traces")
    async def list_turns(limit: int = 10) -> dict[str, list[str]]:
        return {"turns": traces.recent_turns(limit)}

    @app.get("/v1/traces/{turn_id}")
    async def get_trace(turn_id: str) -> dict[str, Any]:
        spans = traces.turn(turn_id)
        if not spans:
            raise HTTPException(404, "unknown turn")
        return {"turn_id": turn_id, "spans": spans}

    @app.post("/v1/ingest")
    def ingest(req: IngestRequest) -> dict[str, Any]:
        # Not async: a year of mail takes minutes, and on the event loop it would
        # freeze every turn and approval. The lock stops two imports duplicating.
        with ingest_lock:
            return ingestor.ingest_path(req.path)

    @app.post("/v1/memory/query")
    async def memory_query(req: RecallRequest) -> dict[str, Any]:
        hits = memory.recall(req.q, k=req.k)
        return {
            "hits": [
                {"event_id": h.event_id, "source": h.source, "trusted": h.trusted,
                 "ts": h.ts, "text": h.text, "rank": h.rank, "kind": h.kind}
                for h in hits
            ]
        }

    @app.post("/v1/memory/forget")
    async def memory_forget(req: ForgetRequest) -> dict[str, Any]:
        return memory.forget(req.event_id, req.reason)

    @app.post("/v1/memory/reindex")
    async def memory_reindex() -> dict[str, int]:
        return {"reprojected": memory.reindex()}

    @app.get("/v1/graph")
    async def graph(entity: str = "", limit: int = 20) -> dict[str, Any]:
        if not entity.strip():
            return {"entities": memory.entities(limit)}
        found = memory.related(entity, limit)
        if found is None:
            raise HTTPException(404, "nothing in memory mentions that")
        return found

    @app.get("/v1/events")
    async def get_events(limit: int = 20) -> dict[str, Any]:
        return {"events": [e.model_dump(mode="json") for e in events.recent(limit=limit)]}

    @app.get("/v1/missions")
    async def list_missions() -> dict[str, Any]:
        """Unfinished missions, for a surface that wants to show what is still owed.

        `active()` deliberately excludes failed ones, but a mission that stopped on
        a failed step is precisely the one nobody remembers is waiting — so this
        reports both, with the status attached.
        """
        open_ = list(missions.active())
        seen = {m.id for m in open_}
        for ev in events.recent(types=[EventType.MISSION_CREATED.value], limit=1000):
            mid = ev.payload["mission_id"]
            if mid in seen:
                continue
            state = missions.state(mid)
            if state is not None and state.status == "failed":
                open_.append(state)
        return {
            "missions": [
                {
                    "id": m.id,
                    "goal": m.goal,
                    "status": m.status,
                    "steps": len(m.steps),
                    "next_step": m.next_step,
                }
                for m in open_
            ]
        }

    running: set[str] = set()  # missions being run right now

    @app.post("/v1/missions/{mission_id}/run")
    async def run_mission(mission_id: str) -> StreamingResponse:
        """Run or resume a mission here, so its cards reach every surface."""
        if missions.state(mission_id) is None:
            raise HTTPException(404, "no such mission")
        if mission_id in running:
            raise HTTPException(409, "this mission is already running")

        async def sse() -> Any:
            # Checked again: two requests can both pass the check above before
            # either stream starts, and a step must never run twice.
            if mission_id in running:
                yield 'data: {"kind": "error", "message": "this mission is already running"}\n\n'
                return
            running.add(mission_id)
            try:
                runner = MissionRunner(config, missions, policy, executor, approvals)
                async for ev in runner.run(mission_id):
                    yield f"data: {stream_event_json(ev)}\n\n"
            finally:
                running.discard(mission_id)

        return StreamingResponse(sse(), media_type="text/event-stream")

    @app.get("/v1/health")
    async def health(request: Request) -> dict[str, Any]:
        # Open, because the CLI needs it to find an already-running gateway and to
        # warn about a stale one, and both must work before anything holds a token.
        # An anonymous caller therefore gets the two facts those checks need and
        # nothing else: provider, model, spend and chain state describe the
        # person's setup and are not a stranger's business.
        if not request.state.authenticated:
            return redact_health({}, build)
        governor = _make_governor(config, events)
        spend = governor.month_to_date()
        day = governor.today()
        return {
            # Today's token consumption per provider, so a surface can warn before
            # the free-tier daily allowance runs out and answers silently get worse.
            "today": {
                "day": day.day,
                "tokens": day.total_tokens,
                "calls": day.calls,
                "providers": [
                    {
                        "provider": p.provider,
                        "calls": p.calls,
                        "tokens": p.total_tokens,
                        "cap": p.cap,
                        "call_cap": p.call_cap,
                        "metered_by": p.metered_by,
                        "fraction": round(p.fraction, 3),
                        "calls_left": p.calls_left,
                        "exhausted": p.exhausted,
                        "warning": p.warning,
                    }
                    for p in day.providers
                ],
            },
            "ok": True,
            "authenticated": True,
            # Whether the gateway is reachable from off this machine, so a surface
            # can say so rather than leaving it to be discovered.
            "bind": config.bind,
            "bound_wide": config.bound_wide,
            "provider": gateway.provider,
            # The model actually serving, resolved: "auto" is meaningless to a
            # person staring at a banner, and which local model answered is the
            # single most useful thing to know when the answers feel off.
            "model": str(getattr(gateway._adapter, "model", "")),
            "keyless": not available_cloud_providers(),
            "fallback": gateway.fallback_provider,
            # Providers currently skipped because they said they were out of quota,
            # and when they may be tried again.
            "sidelined": gateway.sidelined,
            "local_brains": list(config.local_brains),  # brains served on-device (S2)
            "routed_capabilities": gateway.routed_capabilities,
            "build": build,
            "audit_chain_valid": policy.verify_audit_chain(),
            "spend": {
                "month": spend.month,
                "total_usd": round(spend.total_usd, 4),
                "budget_usd": spend.budget_usd,
                "over_budget": spend.over_budget,
                "warning": spend.warning,
            },
        }

    @app.get("/v1/mcp")
    async def mcp_state(connect: bool = True) -> dict[str, Any]:
        """Installed plugins and what they are costing.

        Connecting is the default because the honest answer to "what is
        resident?" requires having asked the servers what they offer — a
        registered plugin that will not start costs nothing and must not be
        reported as if it were available. Pass `connect=false` for a registry-only
        listing that spawns nothing.
        """
        if connect:
            await mcp.sync()
        problems = mcp.problems()
        resident = {c.server: c for c in mcp.resident()}
        return {
            "budget": mcp.cost(),
            "servers": [
                {
                    "name": s.name,
                    "command": list(s.command),
                    "enabled": s.enabled,
                    "trust": s.trust,
                    "sandboxed": bool(s.image),
                    "network": s.network or not s.image,
                    "env_passthrough": list(s.env_passthrough),
                    "added": s.added.isoformat(),
                    "problem": problems.get(s.name, ""),
                    "actions": list(resident[s.name].actions) if s.name in resident else [],
                    # Which degradation step this plugin's schema landed on, so a
                    # budget that is quietly costing fidelity is visible.
                    "detail": resident[s.name].detail if s.name in resident else "",
                    "tokens": resident[s.name].tokens if s.name in resident else 0,
                    "rules": {
                        action: decision.value
                        for action, decision in mcp_registry.rules(s.name).items()
                    },
                }
                for s in mcp_registry.servers()
            ],
        }

    voice_now: dict[str, Any] = {"state": "off", "level": 0.0, "at": 0.0}
    voice_turns: deque[dict[str, Any]] = deque(maxlen=8)
    voice_screen: dict[str, Any] = {"seen": 0.0, "press": None, "pressed": 0.0, "ears": "off"}
    voice_words: deque[str] = deque(maxlen=20)

    def voice_off() -> bool:
        # The session reports once a second or more, so this long without is gone.
        return bool(voice_now["state"] == "off" or time.monotonic() - voice_now["at"] > 15)

    @app.post("/v1/voice")
    async def set_voice(body: VoiceState) -> dict[str, bool]:
        if voice_off():
            voice_turns.clear()
        answering = voice_now["state"] in ("thinking", "speaking")
        if body.heard or (body.said and not (answering and voice_turns)):
            voice_turns.append({"heard": body.heard or "", "said": "", "steps": [], "answer": None})
        if voice_turns:
            turn = voice_turns[-1]
            if body.said:
                turn["said"] = body.said
            if body.tool:
                turn["steps"].append({"tool": body.tool, "ok": None})
            if body.ok is not None and turn["steps"]:
                turn["steps"][-1]["ok"] = body.ok
            if body.answer:
                turn["answer"] = body.answer
        voice_now.update(state=body.state, at=time.monotonic())
        return {"ok": True}

    @app.post("/v1/voice/level")
    async def voice_level(body: VoiceLevel) -> dict[str, Any]:
        """How loud it is, several times a second while a screen is open. The reply
        carries back what was pressed there."""
        at = time.monotonic()
        voice_now.update(level=body.level, at=at)
        press = voice_screen["press"] if at - voice_screen["pressed"] < 5 else None
        voice_screen["press"] = None
        watched = at - voice_screen["seen"] < 5
        words = list(voice_words)
        voice_words.clear()
        return {"watched": watched, "press": press, "words": words,
                "ears": voice_screen["ears"] if watched else "off"}

    @app.post("/v1/voice/words")
    async def set_voice_words(body: VoiceWords) -> dict[str, bool]:
        """Something the browser heard. It is treated like anything else said in the
        room, so it can ask for things and never approve them."""
        if voice_off():
            return {"ok": False}
        voice_words.append(body.text)
        return {"ok": True}

    phone_ears: dict[str, Any] = {}  # Whisper and the voice, loaded when a phone first needs them

    def ears() -> Any:
        from core.voice import listen

        if "t" not in phone_ears:
            phone_ears["t"] = listen.WhisperTranscriber(
                config.stt_model, language=config.stt_language, written=config.written_language
            )
        return phone_ears["t"]

    @app.post("/v1/ready")
    def get_ready(voice: bool = False, phone: bool = False) -> dict[str, bool]:
        """Somebody has begun to speak or write, so what is slow to start is started now."""
        orch.warm()
        if phone:
            threading.Thread(target=orch.warm_phone, daemon=True).start()
        if voice:
            with contextlib.suppress(Exception):  # said when there is something to hear
                ears().load()
        return {"ok": True}

    @app.post("/v1/hands")
    async def hands(request: Request) -> dict[str, Any]:
        """Mikey's app on the Android phone asks what to do there next. Nobody else may: what it
        answers is what he believes to be on that screen."""
        if request.state.client != "device:android-app":
            raise HTTPException(403, "only the Android app")
        try:
            came = await request.json()
        except ValueError:
            came = {}
        return await asyncio.to_thread(orch.phone_app.poll, came if isinstance(came, dict) else {})

    @app.post("/v1/voice/hear")
    async def hear_recording(request: Request) -> dict[str, str]:
        """What a phone recorded, as text, worked out on this computer: the phone's own
        recognition would send the sound to Apple or Google."""
        from core.voice import listen
        from core.voice.language import heard_language

        data = await request.body()
        if not data:
            raise HTTPException(422, "no recording")
        if len(data) > MAX_RECORDING_BYTES:
            raise HTTPException(413, "recording too long")
        try:
            heard = await asyncio.to_thread(listen.transcribe_recording, ears(), data)
        except listen.MicrophoneUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — a clip the decoder cannot read
            raise HTTPException(422, "could not read that recording") from exc
        language = heard_language(heard.language, heard.confidence, written=config.written_language)
        return {"text": heard.text, "language": language}

    @app.post("/v1/voice/say")
    def voice_say(body: SayRequest) -> Response:
        """The answer in this computer's voice, so MIKEY sounds the same on the phone.
        The same steps `mikey jarvis` takes: which language to say, then speakable text."""
        from core.voice.language import choose_spoken
        from core.voice.synth import make_synth
        from core.voice.text import speakable

        if "s" not in phone_ears:
            phone_ears["s"] = make_synth(config.voice_synth, config.voice_name)
        synth = phone_ears["s"]
        if synth is None:
            raise HTTPException(503, "voice is off on this computer")
        private = body.tier == "T0"
        language = body.spoken_language or config.written_language
        choice = choose_spoken(
            written=body.text, spoken=body.spoken, language=language,
            written_language=config.written_language,
            can_speak=synth.speaks(language, private=private), private=private,
        )
        audio = synth.render(
            speakable(choice.text, language=choice.language),
            Tier.T0 if private else Tier.T1, choice.language,
        )
        if audio is None:
            raise HTTPException(503, "no voice could say this")
        # The neural voice sends MP3, Windows' own a WAV.
        return Response(audio, media_type="audio/wav" if audio[:4] == b"RIFF" else "audio/mpeg")

    @app.post("/v1/voice/press")
    async def voice_press(body: VoicePress) -> dict[str, bool]:
        voice_screen.update(press=body.what, pressed=time.monotonic())
        return {"ok": not voice_off()}

    @app.get("/v1/voice")
    async def get_voice(
        ears: Literal["off", "on", "busy"] = "off", since: str = ""
    ) -> dict[str, Any]:
        """`since`: the state the screen already has, to be told when it changes. A page in
        a background tab cannot keep time itself, so it waits here instead."""
        voice_screen.update(seen=time.monotonic(), ears=ears)
        for _ in range(20 if since else 0):
            if since != ("off" if voice_off() else voice_now["state"]):
                break
            await asyncio.sleep(0.05)
        if voice_off():
            return {"state": "off", "level": 0.0, "turns": []}
        return {"state": voice_now["state"], "level": voice_now["level"],
                "turns": list(voice_turns)}

    @app.get("/v1/nudges")
    async def list_nudges() -> dict[str, Any]:
        """What M.I.K.E.Y would say unprompted, and why it hasn't yet.

        Reading this does NOT deliver them: a surface decides whether anyone is
        actually there, and confirms with the POST below. Otherwise a health check
        would silently consume the thing you were meant to be told."""
        pending = nudges.pending()
        return {
            # So the surface can stop raising a kind the person keeps waving away.
            "dismissals": nudges.dismissals_by_kind(),
            "nudges": [
                {
                    "id": n.id,
                    "kind": n.kind,
                    "text": n.text,
                    "detail": n.detail,
                    "urgency": n.urgency,
                    "created": n.created.isoformat(),
                }
                for n in pending
            ]
        }

    @app.post("/v1/nudges/{nudge_id}")
    async def close_nudge(nudge_id: str, decision: NudgeDecision) -> dict[str, bool]:
        nudges.deliver(nudge_id, how=decision.how, outcome=decision.outcome)
        return {"ok": True}

    @app.get("/v1/brief")
    async def get_brief(hours: int = 24) -> dict[str, Any]:
        from datetime import datetime, timedelta

        from core.events.schema import now as _now
        from core.proactive.agenda import meetings
        from core.proactive.brief import compose

        sentinel.tick()  # look before briefing, so it reflects this moment
        at = _now()
        brief = compose(
            events,
            nudges.pending(),
            missions_open=len(missions.active()),
            since=at - timedelta(hours=max(1, hours)),
            at=at,
        )
        return {
            "since": brief.since.isoformat(),
            "quiet": brief.quiet,
            "lines": brief.lines(),
            "spoken": brief.spoken(),
            "nudges": [{"id": n.id, "kind": n.kind, "urgency": n.urgency} for n in brief.nudges],
            # What is coming in the next day, soonest first.
            "next": sorted(
                [{"at": r.due.isoformat(), "text": r.text or "Timer", "all_day": False}
                 for r in reflex.reminders.pending() if r.due < at + timedelta(hours=24)]
                + [{"at": m.start.isoformat(), "text": m.title, "all_day": m.all_day}
                   for m in meetings(events, at, at + timedelta(hours=24))],
                key=lambda n: datetime.fromisoformat(str(n["at"])),
            )[:5],
        }

    @app.on_event("startup")
    async def start_sentinel() -> None:
        if any(d.name == "android-app" for d in devices.devices()):
            # It calls by voice at any time, and the first time should not be the slow one.
            def early() -> None:
                with contextlib.suppress(Exception):
                    ears().load()

            threading.Thread(target=early, daemon=True).start()
        async def watch_loop() -> None:
            # Looking is cheap (a few indexed reads) and costs no model call, so the
            # interval is set by how stale a warning may be, not by expense.
            while True:
                try:
                    await asyncio.to_thread(sentinel.tick)
                except Exception:  # noqa: BLE001 — a watchdog must not take the gateway down
                    pass
                await asyncio.sleep(config.proactive_interval_s)

        async def reminder_loop() -> None:
            # Its own loop: a reminder was asked for, so it comes on time and
            # whether or not MIKEY_PROACTIVE is on.
            while True:
                try:
                    for nudge in await asyncio.to_thread(reflex.reminders.fire_due, nudges):
                        await asyncio.to_thread(notify, "M.I.K.E.Y", nudge.text)
                except Exception:  # noqa: BLE001 — as above
                    pass
                await asyncio.sleep(1)

        # Ready before anybody asks to open something.
        threading.Thread(target=installed_apps, daemon=True).start()
        app.state.loops = [asyncio.create_task(reminder_loop())]
        if config.proactive:
            app.state.loops.append(asyncio.create_task(watch_loop()))

    @app.on_event("shutdown")
    async def shutdown() -> None:
        for task in app.state.loops:
            task.cancel()
        # Before the executor, so a plugin subprocess is never orphaned by a
        # shutdown that failed halfway.
        await mcp.close()
        await executor.close()

    return app
