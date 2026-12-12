"""Central configuration. Everything overridable via environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _default_home() -> Path:
    return Path(os.environ.get("MIKEY_HOME", str(Path.home() / ".mikey")))


# Cloud providers M.I.K.E.Y *can* speak to — none of which it speaks to by
# default. M.I.K.E.Y is keyless and on-device: the local model answers every
# turn, nothing is sent anywhere, and no API key is read even if one happens to
# be sitting in the environment.
#
# That last clause is the point. An exported GROQ_API_KEY used to silently make
# a cloud provider primary, which is how a decommissioned remote model
# (llama-3.3-70b-versatile, retired by Groq) turned every single turn into a
# 404 on a machine that had a perfectly good local model running the whole time.
# Keys are now opt-in and explicit: set MIKEY_ALLOW_CLOUD=1 to let them count.
CLOUD_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("anthropic", "ANTHROPIC_API_KEY"),
    ("groq", "GROQ_API_KEY"),
    ("cerebras", "CEREBRAS_API_KEY"),
    ("gemini", "GEMINI_API_KEY"),
)

# Local models worth being, in descending order of how well they hold a persona
# and call tools, filtered at startup by what is actually pulled. The list is a
# preference, not a requirement: whatever is installed wins, and llama3.2 is the
# floor because it is small enough to be on any machine that runs Ollama at all.
LOCAL_MODEL_PREFERENCE: tuple[str, ...] = (
    "qwen3:14b",
    "qwen3:8b",
    "qwen2.5:7b-instruct",
    "llama3.1:8b",
    "mistral-nemo",
    "llama3.2",
)


def cloud_enabled() -> bool:
    """Whether API keys in the environment are allowed to mean anything.

    Off unless MIKEY_ALLOW_CLOUD says otherwise. A key present on the machine is
    not consent to use it."""
    return os.environ.get("MIKEY_ALLOW_CLOUD", "0").lower() not in ("0", "", "false", "no", "off")


def available_cloud_providers() -> list[str]:
    """Cloud providers with a key present, in preference order — empty unless
    cloud use has been explicitly turned on."""
    if not cloud_enabled():
        return []
    return [name for name, env in CLOUD_PROVIDERS if os.environ.get(env)]


def _detect_provider() -> str:
    providers = available_cloud_providers()
    return providers[0] if providers else "ollama"


@dataclass(frozen=True)
class Config:
    home: Path = field(default_factory=_default_home)
    port: int = field(default_factory=lambda: int(os.environ.get("MIKEY_PORT", "43110")))
    # --- gateway exposure (E0, docs/06 §3) ---
    # Which interface the gateway listens on. This default *was* the entire
    # security model: nothing but local processes could reach the gateway, so no
    # endpoint needed a credential. Binding anywhere else makes
    # POST /v1/approvals/{id} reachable from the network — and that endpoint
    # approves destructive actions — so the bearer token in core/gateway/auth.py
    # is mandatory either way, and binding wide prints a warning naming the
    # interface. Default unchanged; a phone needs "0.0.0.0" or a Tailscale address.
    bind: str = field(default_factory=lambda: os.environ.get("MIKEY_BIND", "127.0.0.1"))
    # Extra browser origins allowed to call the gateway, comma-separated. Loopback
    # is always allowed (auth.default_origins); a native client sends no Origin
    # header and is governed by the token alone.
    extra_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip()
            for o in os.environ.get("MIKEY_ALLOWED_ORIGINS", "").split(",")
            if o.strip()
        )
    )
    provider: str = field(default_factory=lambda: os.environ.get("MIKEY_PROVIDER", _detect_provider()))
    anthropic_model: str = field(
        default_factory=lambda: os.environ.get("MIKEY_MODEL", "claude-sonnet-5")
    )
    # MIKEY_PROVIDER=claude: the Claude Code login on this computer, no API key.
    # "sonnet" and "haiku" follow the latest model of that name.
    claude_model: str = field(default_factory=lambda: os.environ.get("MIKEY_CLAUDE_MODEL", "sonnet"))
    # Push services require a contact for whoever sends; Apple refuses a made-up
    # local one, so an iPhone may need a real mailto: or https: address here.
    push_subject: str = field(
        default_factory=lambda: os.environ.get("MIKEY_PUSH_SUBJECT", "mailto:push@example.com")
    )
    ollama_base_url: str = field(
        # Not "localhost": Windows tries IPv6 first, where Ollama is not listening, and
        # that cost two seconds on every call.
        default_factory=lambda: os.environ.get("MIKEY_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    # "auto" resolves at startup to the best model actually pulled (see
    # LOCAL_MODEL_PREFERENCE). Name one explicitly with MIKEY_OLLAMA_MODEL to pin it.
    ollama_model: str = field(
        default_factory=lambda: os.environ.get("MIKEY_OLLAMA_MODEL", "auto")
    )
    # The local model's context window, in tokens. The system prompt and native tools
    # take ~3,300; a full history, memories, the plugin budget, one tool result and
    # the reply bring a busy turn to ~12k. Costs ~1 GB more RAM than 4096 did, so lower
    # it on a small machine.
    ollama_num_ctx: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_OLLAMA_CTX", "12288"))
    )
    groq_model: str = field(
        # Groq retires models without warning and answers a retired name with a
        # 404, so this tracks a current one. Only ever used with MIKEY_ALLOW_CLOUD=1.
        default_factory=lambda: os.environ.get("MIKEY_GROQ_MODEL", "openai/gpt-oss-120b")
    )
    # The other two free tiers. Both are far roomier than Groq's 100k tokens/day —
    # which is the whole reason they are here: one free tier is a single point of
    # failure, and its failure mode is every answer for the rest of the day coming
    # from a 3B local model.
    cerebras_model: str = field(
        default_factory=lambda: os.environ.get("MIKEY_CEREBRAS_MODEL", "gpt-oss-120b")
    )
    gemini_model: str = field(
        default_factory=lambda: os.environ.get("MIKEY_GEMINI_MODEL", "gemini-2.5-flash")
    )
    # Hybrid routing: when a cloud provider is primary, fall back to a local
    # Ollama model on rate-limit/offline. Set MIKEY_LOCAL_FALLBACK=0 to disable.
    local_fallback: bool = field(
        default_factory=lambda: os.environ.get("MIKEY_LOCAL_FALLBACK", "1") != "0"
    )
    fallback_ollama_model: str = field(
        default_factory=lambda: os.environ.get(
            "MIKEY_FALLBACK_MODEL", os.environ.get("MIKEY_OLLAMA_MODEL", "auto")
        )
    )
    # Per-brain localization (sovereignty S2): brain names served by the local
    # model instead of the cloud primary, e.g. MIKEY_LOCAL_BRAINS=conversation,critic.
    # Cloud fallback is preserved for each. Empty by default — opt in per brain as
    # its local quality passes the shadow/eval gate (`mikey reasoning-eval`).
    local_brains: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            b.strip() for b in os.environ.get("MIKEY_LOCAL_BRAINS", "").split(",") if b.strip()
        )
    )
    # Privacy-tier classification (sovereignty S3): mark plainly-private turns Tier-0
    # so the gateway keeps them on-device and the exporter excludes them from cloud
    # training. On by default; set MIKEY_TIER_CLASSIFY=0 to treat every turn as T1.
    tier_classify: bool = field(
        default_factory=lambda: os.environ.get("MIKEY_TIER_CLASSIFY", "1") != "0"
    )
    # Sampling. Temperature stays low for a factual assistant, but NOT at 0.2 —
    # open-weight models fall into repetition loops most readily at very low
    # temperature, which is how a live turn produced a paragraph of self-negating
    # text. The cap bounds any loop that still starts (and a real derivation fits).
    temperature: float = field(
        default_factory=lambda: float(os.environ.get("MIKEY_TEMPERATURE", "0.3"))
    )
    max_output_tokens: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_MAX_OUTPUT_TOKENS", "1536"))
    )
    # Semantic retrieval via a local embedding model (degrades to keyword-only if
    # the model/Ollama is unavailable). Set MIKEY_VECTORS=0 to disable entirely.
    local_vectors: bool = field(
        default_factory=lambda: os.environ.get("MIKEY_VECTORS", "1") != "0"
    )
    embed_model: str = field(
        default_factory=lambda: os.environ.get("MIKEY_EMBED_MODEL", "nomic-embed-text")
    )
    # Approximate context budget for conversation history, in characters
    # (~4 chars/token). Kept lean so a turn's several model calls stay under the
    # provider's per-minute token limit and don't get bounced to the local model.
    context_budget_chars: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_CONTEXT_CHARS", "10000"))
    )
    # Independent verification of reasoning answers. "flagged" (default) spends a
    # second model call only when the reply looks like an asserted-not-derived answer;
    # "always" checks every reasoning answer (slower, costlier, catches more); "off"
    # restores self-verification only. MIKEY_VERIFY_REASONING.
    verify_reasoning: str = field(
        default_factory=lambda: os.environ.get("MIKEY_VERIFY_REASONING", "flagged").lower()
    )
    # Cost governor (Gen 3): USD of cloud inference allowed per calendar month.
    # Once it's spent, the gateway serves from the local model instead of the cloud
    # — spend stops, M.I.K.E.Y keeps working. Set MIKEY_MONTHLY_BUDGET_USD=0 to
    # disable enforcement entirely (usage is still tracked, so `mikey spend` works).
    monthly_budget_usd: float = field(
        default_factory=lambda: float(os.environ.get("MIKEY_MONTHLY_BUDGET_USD", "10"))
    )
    # The other budget, and on a free plan the one that actually bites: tokens per
    # DAY. 0 uses the built-in free-tier table (core.cost.governor); set
    # MIKEY_DAILY_TOKEN_CAP to your real allowance if you've moved off the free
    # tier, so the gauge tells the truth instead of crying wolf.
    daily_token_cap: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_DAILY_TOKEN_CAP", "0"))
    )
    # --- MCP plugins (E1, ADR-002) ---
    # Ceiling on ALL resident tool schemas, native and plugin, in tokens. This is
    # a recurring cost, not a one-off: every schema is re-sent on every model call
    # of every step of every turn. The 12 native tools alone are ~1,575 tokens —
    # about 65% of a turn's input — so the headroom here is what plugins share,
    # and adding the twentieth plugin shrinks the other nineteen rather than
    # quietly blowing the budget. `mikey mcp tools` prints the arithmetic.
    #
    # It is also a quality dial, not only a cost one: tool-selection accuracy
    # falls as option count rises, and an 8B local model handed 200 schemas picks
    # wrong. Raise it if you run a large-context cloud model and have measured
    # that routing still holds (`mikey reasoning-eval`).
    tool_schema_budget: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_TOOL_SCHEMA_BUDGET", "4000"))
    )
    # --- proactivity (Gen 4) ---
    # Whether M.I.K.E.Y may notice things and say them without being asked. The
    # watching itself costs no model call — it reads the log — so the interval is
    # set by how stale a warning may be, not by expense. MIKEY_PROACTIVE=0 to keep
    # it strictly reactive.
    proactive: bool = field(
        default_factory=lambda: os.environ.get("MIKEY_PROACTIVE", "1") != "0"
    )
    proactive_interval_s: int = field(
        default_factory=lambda: int(os.environ.get("MIKEY_PROACTIVE_INTERVAL", "300"))
    )
    # --- voice (optional: `uv sync --extra voice`) ---
    # Which voice speaks. "local" = Windows' own speech: offline, private, robotic.
    # "edge" = Microsoft's neural voices: sounds human, but sends the text of every
    # spoken reply over the network — so it is never used for a Tier-0 turn, which
    # falls back to the local voice instead. "off" = text only.
    voice_synth: str = field(
        default_factory=lambda: os.environ.get("MIKEY_VOICE", "local").lower()
    )
    voice_name: str = field(default_factory=lambda: os.environ.get("MIKEY_VOICE_NAME", ""))
    # Speech recognition always runs on-device. Measured on this CPU over the same
    # seven clips (English and Hindi), int8:
    #   tiny.en  0.35s/utterance  English only, and it mishears — "what's a neural
    #                             network" came back as "what's in neural network",
    #                             "good night" as "good light"
    #   base     1.40s            WORSE at English than tiny.en, and it writes Hindi
    #                             in Urdu script. Not a useful middle step.
    #   small    2.3s pinned / 4.3s auto-detect — the first model that hears both
    #                             languages properly. This is the default because
    #                             being misheard costs a whole turn.
    stt_model: str = field(default_factory=lambda: os.environ.get("MIKEY_STT_MODEL", "small"))
    # Which language it listens for. Pinned to English by default, which is a
    # change made from evidence rather than taste.
    #
    # "auto" asks Whisper to pick from ninety-nine languages per utterance. On a
    # clip a second long that is close to guessing, and a wrong guess is not a
    # worse transcript — it is the wrong script. Measured over one live session
    # on this machine's microphone, ordinary English came back as "மாதானி",
    # "¡Vuelo!", "오우" and "੊ੀ Kurz ੋੈ diseases", and the wake word sat there
    # looking broken. Detection is also a separate pass over the audio: ~2.3s
    # pinned against ~4.3s detected (see WhisperTranscriber's table).
    #
    # So: faster AND more reliable, at the cost of hearing Hindi. Set
    # MIKEY_STT_LANG=hi to listen in Hindi instead, or =auto for the old
    # behaviour — core/voice/listen.py now constrains any detection to the
    # languages M.I.K.E.Y actually speaks, so "auto" is no longer the hazard it
    # was. Bilingual speech still works; it just has to be asked for.
    stt_language: str = field(
        default_factory=lambda: os.environ.get("MIKEY_STT_LANG", "en").lower()
    )
    # The language M.I.K.E.Y writes in, always — the screen stays in one language
    # even when the conversation is spoken in another. Speech follows the speaker.
    written_language: str = field(
        default_factory=lambda: os.environ.get("MIKEY_WRITTEN_LANG", "en").lower()
    )
    # --- wake word ---
    # Whether `mikey voice` waits to be called by name before treating what it
    # hears as a turn. Off by default: a deliberate `mikey voice` session is a
    # conversation you started, and making you say the name every time would be
    # friction for nothing. On (`--wake`, or MIKEY_WAKE=1) is what makes it safe to
    # leave running in a room, because everything not addressed to it is dropped.
    wake_word: bool = field(
        default_factory=lambda: os.environ.get("MIKEY_WAKE", "0") not in ("0", "", "false", "no")
    )
    # Override the name it answers to. Empty keeps the built-in family, which
    # tolerates the spellings Whisper actually produces for "Mikey" (Mickey, Mika,
    # Mike...). A custom phrase is matched literally and gets no such tolerance.
    wake_phrase: str = field(default_factory=lambda: os.environ.get("MIKEY_WAKE_PHRASE", ""))
    # How long it keeps answering after being called, so follow-ups don't each need
    # the name. Measured from the last thing you said, not from waking.
    wake_timeout_s: float = field(
        default_factory=lambda: float(os.environ.get("MIKEY_WAKE_TIMEOUT", "45"))
    )
    # How long a spoken session waits at an approval card before denying it. Only
    # voice uses this: at a keyboard, waiting forever is right. Hands-free it is
    # not, because the loop cannot hear anything while it waits — an unanswered
    # card stops M.I.K.E.Y listening at all, which from across the room looks
    # exactly like it has crashed. A denial you can retry is the better failure.
    voice_approval_timeout_s: float = field(
        default_factory=lambda: float(os.environ.get("MIKEY_VOICE_APPROVAL_TIMEOUT", "60"))
    )
    # Where you are, for the weather. Sent to Open-Meteo, and only when you ask for the
    # weather or a briefing. Empty means it asks you for a place instead.
    place: str = field(default_factory=lambda: os.environ.get("MIKEY_PLACE", "").strip())
    device_id: str = field(default_factory=lambda: os.environ.get("MIKEY_DEVICE", "dev_desktop_1"))

    @property
    def db_path(self) -> Path:
        return self.home / "mikey.db"

    @property
    def token_path(self) -> Path:
        """Where the gateway's bearer token lives. Beside the log, not in it: the
        event log is exportable and syncable, and a credential must be neither."""
        return self.home / "gateway.token"

    @property
    def bound_wide(self) -> bool:
        """Whether the gateway is reachable from anywhere but this machine."""
        return self.bind not in ("127.0.0.1", "localhost", "::1", "[::1]")

    def browser_origins(self) -> tuple[str, ...]:
        """Origins a browser may call from: loopback, plus anything configured."""
        from core.gateway.auth import default_origins

        return default_origins(self.port) + self.extra_origins

    @property
    def workspace(self) -> Path:
        return Path(os.environ.get("MIKEY_WORKSPACE", str(self.home / "workspace")))

    def ensure_dirs(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.workspace.mkdir(parents=True, exist_ok=True)


CONFIG = Config()
