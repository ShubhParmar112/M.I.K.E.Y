"""Ollama adapter — Tier-0 local inference (no data leaves the machine)."""

from __future__ import annotations

import json
import sys
from typing import Any

import httpx

from core.models.degeneration import clean_reply, recover_collapse
from core.models.gateway import ChatMessage, ModelResponse, ModelUnavailable, ToolCall
from core.events.schema import ulid


# Re-sample settings for a reply that collapsed into a repetition loop: warmer, and
# with repetition costlier, than the normal call that just looped.
RESAMPLE_TEMPERATURE = 0.7
RESAMPLE_REPEAT_PENALTY = 1.3

# Models pulled on this machine, cached for the life of the process. Asking
# Ollama is a localhost round-trip; asking it once per adapter build is free,
# asking it per turn would not be.
_TAGS_CACHE: dict[str, tuple[str, ...]] = {}
_SIZES_MB: dict[str, int] = {}  # pulled model name -> size on disk, filled with the tags

# Memory guard. Ollama does not refuse a load it has no room for: its runner dies
# mid-load and the turn fails with a 500 (seen with Docker Desktop holding the RAM).
# shortcut: thresholds hand-set for llama3.2 on a 2 GB MX450 box; recalibrate on new hardware.
LOW_MEMORY_HEADROOM_MB = 1536  # free RAM beyond the weights needed for the full window
LOW_MEMORY_CTX = 4096  # the KV cache shrinks with the window: ~1 GB less at 12288 -> 4096
# Measured 2026-12-12 with Docker Desktop up: a cold load at 1357 MB free swapped past
# the 300 s timeout; a reload at 2154 MB free answered in 57 s.
MIN_FREE_MB = 1536
UNKNOWN_MODEL_MB = 2048


def free_memory_mb() -> int | None:
    """Physical RAM available right now, or None where it cannot be read."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong)
                    for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "aext")
                ]

            status = _Status()
            status.dwLength = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return int(status.avail // 2**20)
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def installed_models(base_url: str) -> tuple[str, ...]:
    """Model names Ollama has pulled, or () if it cannot be reached."""
    key = base_url.rstrip("/")
    if key in _TAGS_CACHE:
        return _TAGS_CACHE[key]
    try:
        resp = httpx.get(f"{key}/api/tags", timeout=3.0)
        resp.raise_for_status()
        models = resp.json().get("models", [])
        names = tuple(m["name"] for m in models)
        _SIZES_MB.update({m["name"]: int(m.get("size", 0)) // 2**20 for m in models})
    except Exception:
        names = ()
    _TAGS_CACHE[key] = names
    return names


def resolve_model(base_url: str, model: str) -> str:
    """Turn the configured model name into one Ollama can actually serve.

    "auto" picks the best pulled model from `LOCAL_MODEL_PREFERENCE`; an explicit
    name is honoured as given (including a bare `llama3.2` for a pulled
    `llama3.2:latest`, which Ollama resolves itself). With Ollama unreachable the
    preference list's floor is returned, so the error the user sees is "Ollama is
    not running" rather than something about model names."""
    from core.config import LOCAL_MODEL_PREFERENCE

    if model and model != "auto":
        return model
    names = installed_models(base_url)
    bare = {n.split(":")[0] for n in names}
    for want in LOCAL_MODEL_PREFERENCE:
        if want in names or want in bare or f"{want}:latest" in names:
            return want
    # Nothing from the preference list is pulled: use whatever generative model
    # IS there before giving up (embedding-only models excluded by name).
    for n in names:
        if "embed" not in n:
            return n
    return LOCAL_MODEL_PREFERENCE[-1]


class OllamaAdapter:
    name = "ollama"
    local = True  # runs on-device; the Gateway may serve Tier-0 data here

    @property
    def model(self) -> str:
        return self._model

    def __init__(
        self,
        base_url: str,
        model: str,
        transport: httpx.AsyncBaseTransport | None = None,
        keep_alive: str = "30m",
        num_predict: int = 512,
        temperature: float = 0.3,
        repeat_penalty: float = 1.15,
        num_ctx: int = 12288,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = resolve_model(self._base_url, model)
        self._transport = transport  # injectable for tests
        self._keep_alive = keep_alive  # keep the model resident: no ~77s cold reloads
        self._num_predict = num_predict  # cap the reply so a local turn stays snappy
        self._temperature = temperature
        self._num_ctx = num_ctx
        # A small local model loops far more readily than the cloud one, and here we
        # can ask the runtime to prevent it outright rather than detect it after the
        # fact. >1.0 makes repeating a recent token progressively costlier.
        self._repeat_penalty = repeat_penalty

    async def complete(
        self,
        system: str,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
    ) -> ModelResponse:
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "user":
                wire.append({"role": "user", "content": m.text})
            elif m.role == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.text}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {"function": {"name": tc.name, "arguments": tc.arguments}}
                        for tc in m.tool_calls
                    ]
                wire.append(msg)
            elif m.role == "tool_result":
                wire.append({"role": "tool", "content": m.text})

        body: dict[str, Any] = {
            "model": self._model,
            "messages": wire,
            "stream": False,
            "keep_alive": self._keep_alive,
            "options": {
                "num_predict": self._num_predict,
                "temperature": self._temperature,
                "repeat_penalty": self._repeat_penalty,
                # Without this Ollama picks its own window (4096 on a small GPU)
                # and silently drops whatever does not fit.
                "num_ctx": self._num_ctx,
            },
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["input_schema"],
                    },
                }
                for t in tools
            ]

        num_ctx = await self._fit_window()
        if num_ctx != self._num_ctx:
            body["options"]["num_ctx"] = num_ctx
        answer = clean_reply(await self._post(body))

        async def resample() -> ModelResponse:
            retry_body = dict(body)
            retry_body.pop("tools", None)  # we know this turn ends in prose
            retry_body["options"] = {
                **body["options"],
                "temperature": RESAMPLE_TEMPERATURE,
                "repeat_penalty": RESAMPLE_REPEAT_PENALTY,
            }
            return await self._post(retry_body)

        return await recover_collapse(answer, resample)

    def _names(self) -> tuple[str, str]:
        return self._model, self._model if ":" in self._model else f"{self._model}:latest"

    async def _loaded_window(self) -> int | None:
        """The context window Ollama holds this model with, or None if it is not loaded."""
        try:
            async with httpx.AsyncClient(timeout=3.0, transport=self._transport) as client:
                resp = await client.get(f"{self._base_url}/api/ps")
            for m in resp.json().get("models", []):
                if m.get("name") in self._names():
                    return int(m.get("context_length") or self._num_ctx)
        except Exception:
            pass
        return None

    async def _fit_window(self) -> int:
        """The context window this call can afford, or ModelUnavailable when loading
        the model now would crash Ollama for lack of RAM."""
        free = free_memory_mb()
        model_mb = next(
            (_SIZES_MB[n] for n in self._names() if _SIZES_MB.get(n)), UNKNOWN_MODEL_MB
        )
        if free is None or free >= model_mb + LOW_MEMORY_HEADROOM_MB:
            return self._num_ctx
        loaded = await self._loaded_window()
        if loaded is not None:
            return loaded  # any other window makes Ollama reload the model
        if free >= MIN_FREE_MB:
            return min(self._num_ctx, LOW_MEMORY_CTX)
        raise ModelUnavailable(
            "ollama",
            f"only {free} MB of memory is free, too little to load {self._model} "
            "(close Docker Desktop or other large apps); fixed commands still work",
        )

    async def _post(self, body: dict[str, Any]) -> ModelResponse:
        async with httpx.AsyncClient(timeout=300.0, transport=self._transport) as client:
            try:
                resp = await client.post(f"{self._base_url}/api/chat", json=body)
            except httpx.TimeoutException as exc:
                raise ModelUnavailable(
                    "ollama", "timed out (loading the model may be too slow with memory this short)"
                ) from exc
            except httpx.TransportError as exc:
                # As a fallback provider, "not running" is the common case — say so
                # in terms the gateway can relay to the user.
                raise ModelUnavailable(
                    "ollama", "not running (is Ollama installed and started?)"
                ) from exc
            if resp.status_code == 404:
                raise ModelUnavailable(
                    "ollama", f"model '{self._model}' not pulled (run: ollama pull {self._model})"
                )
            if resp.status_code >= 500:
                # Usually the runner dying for lack of memory; the server itself survives,
                # so the next turn can load again once memory is back.
                raise ModelUnavailable("ollama", f"model runner failed: {resp.text[:200]}")
            resp.raise_for_status()
            data = resp.json()

        message = data.get("message", {})
        tool_calls = [
            ToolCall(
                id=ulid(),
                name=tc["function"]["name"],
                arguments=tc["function"]["arguments"]
                if isinstance(tc["function"]["arguments"], dict)
                else json.loads(tc["function"]["arguments"]),
            )
            for tc in message.get("tool_calls", [])
        ]
        return ModelResponse(text=message.get("content", ""), tool_calls=tool_calls)
