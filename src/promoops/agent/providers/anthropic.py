"""Anthropic provider: official ``anthropic`` SDK, Messages API, manual tool-use loop (spec 3, FR-3-1, §4).

Request defaults (spec 3 §4):
- model `claude-opus-5-5` (configurable), adaptive thinking, explicit `effort`;
- non-streaming, `max_tokens` per turn from the run budget;
- `tool_choice: auto` (forced tool choice is rejected by this model);
- automatic prompt caching over a stable prefix: tools sorted by name, a system prompt without timestamps;
- server-side refusal fallbacks (`fallbacks: "default"`), unless disabled.

The transcript is append-only: each assistant `content` is sent back exactly as received, thinking and
fallback blocks included (preserved thinking).
"""

from collections.abc import Sequence
from typing import Any, Literal

import anthropic
from anthropic import AsyncAnthropic

from promoops.agent.providers.base import LLMSession, ProviderError, ProviderMode
from promoops.agent.types import ModelTurn, ToolCall, ToolResult, ToolSpec, TurnStop, UsageEntry

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Above about this many output tokens the SDK requires streaming for a non-streaming call (review R3-04).
MAX_NON_STREAMING_OUTPUT_TOKENS = 21_000
Effort = Literal["low", "medium", "high", "xhigh", "max"]

_STOPS: dict[str, TurnStop] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}


def map_api_error(exc: Exception) -> ProviderError:
    """Typed SDK exceptions, most specific first (never string matching)."""
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError("LLM_RATE_LIMITED", "The LLM provider rate-limited the request.")
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return ProviderError("LLM_AUTH", "The LLM provider rejected the credentials.")
    if isinstance(exc, anthropic.BadRequestError | anthropic.NotFoundError):
        return ProviderError("LLM_BAD_REQUEST", "The LLM provider rejected the request.")
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code >= 500:
            return ProviderError("LLM_UNAVAILABLE", f"The LLM provider failed (HTTP {exc.status_code}).")
        return ProviderError("LLM_ERROR", f"The LLM provider returned HTTP {exc.status_code}.")
    if isinstance(exc, anthropic.APIConnectionError):  # includes APITimeoutError
        return ProviderError("LLM_CONNECTION", "The LLM provider could not be reached.")
    return ProviderError("LLM_ERROR", "Unexpected LLM provider failure.")


def usage_entries(message: Any, requested_model: str) -> tuple[UsageEntry, ...]:
    """Per-attempt usage. With fallbacks, `usage.iterations` is the source of truth and each attempt is
    billed at the rates of the model that ran it; top-level usage covers only the final attempt."""
    usage = message.usage
    iterations = getattr(usage, "iterations", None) or []
    if iterations:
        return tuple(
            UsageEntry(
                # A declined first attempt without a model is the *requested* model, not the fallback
                # that served the message (review R3-08).
                model=getattr(it, "model", None)
                or (message.model if it.type == "fallback_message" else requested_model),
                input_tokens=it.input_tokens or 0,
                output_tokens=it.output_tokens or 0,
                cache_creation_input_tokens=it.cache_creation_input_tokens or 0,
                cache_read_input_tokens=it.cache_read_input_tokens or 0,
            )
            for it in iterations
        )
    return (
        UsageEntry(
            model=message.model,
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
            cache_read_input_tokens=usage.cache_read_input_tokens or 0,
        ),
    )


def to_turn(message: Any, requested_model: str) -> ModelTurn:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in message.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "tool_use":
            # The SDK parses the input JSON; anything but an object is passed on and rejected by the
            # orchestrator as INVALID_ARGUMENT rather than executed.
            arguments = block.input if isinstance(block.input, dict) else {"__invalid__": block.input}
            calls.append(ToolCall(id=block.id, name=block.name, arguments=arguments))
    raw = message.stop_reason or ""
    return ModelTurn(
        stop=_STOPS.get(raw, "other"),
        text="\n".join(t for t in texts if t),
        tool_calls=tuple(calls),
        usage=usage_entries(message, requested_model),
        served_by=message.model,
        raw_stop_reason=raw,
    )


class AnthropicSession:
    def __init__(
        self,
        client: AsyncAnthropic,
        *,
        model: str,
        effort: Effort,
        fallbacks: bool,
        system: str,
        tools: Sequence[ToolSpec],
    ) -> None:
        self._client = client
        self._model = model
        self._effort = effort
        self._fallbacks = fallbacks
        self._system = system
        # Sorted for a byte-stable, cacheable prefix.
        self._tools = [
            {"name": t.name, "description": t.description, "input_schema": dict(t.input_schema)}
            for t in sorted(tools, key=lambda t: t.name)
        ]
        self._messages: list[dict[str, Any]] = []

    @property
    def messages(self) -> list[dict[str, Any]]:
        return self._messages

    async def send_user_text(self, text: str, *, max_output_tokens: int) -> ModelTurn:
        self._messages.append({"role": "user", "content": [{"type": "text", "text": text}]})
        return await self._turn(max_output_tokens)

    async def send_tool_results(self, results: Sequence[ToolResult], *, max_output_tokens: int) -> ModelTurn:
        # All results of one assistant turn go back in a single user message, in call order.
        self._messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": r.call_id,
                        "content": r.content,
                        "is_error": r.is_error,
                    }
                    for r in results
                ],
            }
        )
        return await self._turn(max_output_tokens)

    def request_kwargs(self, max_output_tokens: int) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_output_tokens,
            "system": [{"type": "text", "text": self._system}],
            "tools": self._tools,
            "tool_choice": {"type": "auto"},
            "messages": self._messages,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self._effort},
            "cache_control": {"type": "ephemeral"},
        }
        if self._fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    async def _turn(self, max_output_tokens: int) -> ModelTurn:
        try:
            message = await self._client.beta.messages.create(**self.request_kwargs(max_output_tokens))
        except anthropic.AnthropicError as exc:
            raise map_api_error(exc) from exc
        # Append-only history: echo the assistant content unchanged on the next request.
        self._messages.append({"role": "assistant", "content": message.content})
        return to_turn(message, self._model)


class AnthropicProvider:
    def __init__(
        self,
        client: AsyncAnthropic,
        *,
        model: str = DEFAULT_MODEL,
        effort: Effort = "high",
        fallbacks: bool = True,
    ) -> None:
        self._client = client
        self._model = model
        self._effort = effort
        self._fallbacks = fallbacks

    @property
    def mode(self) -> ProviderMode:
        return "anthropic"

    @property
    def model(self) -> str:
        return self._model

    @property
    def label(self) -> str:
        return (
            f"Anthropic {self._model} (effort={self._effort}, fallbacks={'on' if self._fallbacks else 'off'})"
        )

    async def preflight(self) -> None:
        """Fail fast at startup (ADR-0006): resolve credentials and confirm the model through the Models
        API, which bills no tokens. Raises ProviderError."""
        try:
            await self._client.models.retrieve(self._model)
        except anthropic.AnthropicError as exc:
            raise map_api_error(exc) from exc

    def open_session(self, *, system: str, tools: Sequence[ToolSpec]) -> LLMSession:
        return AnthropicSession(
            self._client,
            model=self._model,
            effort=self._effort,
            fallbacks=self._fallbacks,
            system=system,
            tools=tools,
        )
