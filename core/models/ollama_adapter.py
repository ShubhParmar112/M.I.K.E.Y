"""Ollama adapter — Tier-0 local inference (no data leaves the machine)."""

from __future__ import annotations

import json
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


def installed_models(base_url: str) -> tuple[str, ...]:
    """Model names Ollama has pulled, or () if it cannot be reached."""
    key = base_url.rstrip("/")
    if key in _TAGS_CACHE:
        return _TAGS_CACHE[key]
    try:
        resp = httpx.get(f"{key}/api/tags", timeout=3.0)
        resp.raise_for_status()
        names = tuple(m["name"] for m in resp.json().get("models", []))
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

    async def _post(self, body: dict[str, Any]) -> ModelResponse:
        async with httpx.AsyncClient(timeout=300.0, transport=self._transport) as client:
            try:
                resp = await client.post(f"{self._base_url}/api/chat", json=body)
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
