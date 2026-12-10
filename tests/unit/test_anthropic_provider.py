"""AC3-04: the Anthropic provider's wire behaviour, verified against a mocked HTTP transport (no network,
no key, no cost): request shape, append-only transcript, tool results in one message, fallback-aware
usage, typed error mapping and the startup preflight."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from promoops.agent.providers.anthropic import FALLBACK_BETA, AnthropicProvider
from promoops.agent.providers.base import ProviderError
from promoops.agent.types import ToolResult, ToolSpec

TOOLS = [ToolSpec("quoting__prepare_fulfillment_quote", "q", {"type": "object"}),
         ToolSpec("catalog__search_products", "s", {"type": "object", "properties": {"text": {"type": "string"}}})]  # fmt: skip

FIRST = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-abc"},
        {"type": "text", "text": "Checking the catalog."},
        {"type": "tool_use", "id": "toolu_1", "name": "catalog__search_products", "input": {"text": "water bottle"}},
        {"type": "tool_use", "id": "toolu_2", "name": "catalog__search_products", "input": {"text": "mug"}},
    ],
    "stop_reason": "tool_use", "stop_sequence": None,
    "usage": {"input_tokens": 1200, "output_tokens": 80, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 0},
}  # fmt: skip
SECOND = {
    "id": "msg_2", "type": "message", "role": "assistant", "model": "claude-opus-4-8",
    "content": [{"type": "text", "text": "Done."}],
    "stop_reason": "end_turn", "stop_sequence": None,
    "usage": {"input_tokens": 50, "output_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
              "iterations": [
                  {"type": "message", "model": "claude-opus-5-5", "input_tokens": 1500, "output_tokens": 0,
                   "cache_creation_input_tokens": 0, "cache_read_input_tokens": 1000},
                  {"type": "fallback_message", "model": "claude-opus-4-8", "input_tokens": 1500, "output_tokens": 20,
                   "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}]},
}  # fmt: skip


class Recorder:
    def __init__(self, respond: Callable[[httpx2.Request], httpx2.Response]) -> None:
        self.respond, self.requests = respond, []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.respond(request)

    def body(self, i: int) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def client(handler: Callable[[httpx2.Request], httpx2.Response]) -> AsyncAnthropic:
    return AsyncAnthropic(api_key="test-key", base_url="http://anthropic.test", max_retries=0,
                          http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)))  # fmt: skip


def sequence(*bodies: dict[str, Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    queue = list(bodies)
    return lambda _: httpx2.Response(200, json=queue.pop(0))


async def test_request_shape_transcript_and_fallback_usage() -> None:
    rec = Recorder(sequence(FIRST, SECOND))
    provider = AnthropicProvider(client(rec), effort="high", fallbacks=True)
    session = provider.open_session(system="SYSTEM", tools=TOOLS)

    turn = await session.send_user_text(
        "Question?\n\nToday's business date: 2026-12-10.", max_output_tokens=16000
    )
    assert turn.stop == "tool_use" and turn.text == "Checking the catalog."
    assert [(c.id, c.arguments) for c in turn.tool_calls] == [
        ("toolu_1", {"text": "water bottle"}),
        ("toolu_2", {"text": "mug"}),
    ]
    assert [(u.model, u.input_tokens, u.cache_creation_input_tokens) for u in turn.usage] == [
        ("claude-opus-5-5", 1200, 1000)
    ]

    first = rec.body(0)
    assert first["model"] == "claude-opus-5-5" and first["max_tokens"] == 16000
    assert first["thinking"] == {"type": "adaptive"} and first["output_config"] == {"effort": "high"}
    assert first["tool_choice"] == {"type": "auto"} and first["cache_control"] == {"type": "ephemeral"}
    assert [t["name"] for t in first["tools"]] == [
        "catalog__search_products",
        "quoting__prepare_fulfillment_quote",
    ]
    assert first["system"] == [{"type": "text", "text": "SYSTEM"}]
    assert first["fallbacks"] == "default" and FALLBACK_BETA in rec.requests[0].headers["anthropic-beta"]
    assert "temperature" not in first and "budget_tokens" not in json.dumps(first)

    final = await session.send_tool_results(
        [
            ToolResult("toolu_1", '{"products": []}'),
            ToolResult("toolu_2", '{"error_code": "X"}', is_error=True),
        ],
        max_output_tokens=16000,
    )
    second = rec.body(1)
    # Append-only: the assistant content (thinking block and its signature included) is echoed unchanged.
    assert second["messages"][1] == {"role": "assistant", "content": FIRST["content"]}
    assert second["messages"][2] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": '{"products": []}', "is_error": False},
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": '{"error_code": "X"}', "is_error": True}]}  # fmt: skip
    assert second["messages"][0] == first["messages"][0]
    # Served by the fallback model: every attempt is reported with its own model for pricing.
    assert final.stop == "end_turn" and final.served_by == "claude-opus-4-8"
    assert [(u.model, u.output_tokens, u.cache_read_input_tokens) for u in final.usage] == [
        ("claude-opus-5-5", 0, 1000), ("claude-opus-4-8", 20, 0)]  # fmt: skip


async def test_fallbacks_can_be_disabled() -> None:
    rec = Recorder(sequence({**SECOND, "usage": FIRST["usage"]}))
    session = AnthropicProvider(client(rec), fallbacks=False, effort="medium").open_session(
        system="S", tools=TOOLS
    )
    await session.send_user_text("q", max_output_tokens=1000)
    body = rec.body(0)
    assert "fallbacks" not in body and "anthropic-beta" not in rec.requests[0].headers
    assert body["output_config"] == {"effort": "medium"}


@pytest.mark.parametrize(("status", "code"), [(429, "LLM_RATE_LIMITED"), (401, "LLM_AUTH"), (403, "LLM_AUTH"),
                                              (400, "LLM_BAD_REQUEST"), (529, "LLM_UNAVAILABLE"), (500, "LLM_UNAVAILABLE"),
                                              (409, "LLM_ERROR")])  # fmt: skip
async def test_http_errors_map_to_stable_codes(status: int, code: str) -> None:
    error = {"type": "error", "error": {"type": "api_error", "message": "nope"}}
    session = AnthropicProvider(client(lambda _: httpx2.Response(status, json=error))).open_session(
        system="S", tools=TOOLS
    )
    with pytest.raises(ProviderError) as exc:
        await session.send_user_text("q", max_output_tokens=100)
    assert exc.value.code == code


async def test_connection_failure_maps_to_llm_connection() -> None:
    def boom(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    session = AnthropicProvider(client(boom)).open_session(system="S", tools=TOOLS)
    with pytest.raises(ProviderError) as exc:
        await session.send_user_text("q", max_output_tokens=100)
    assert exc.value.code == "LLM_CONNECTION"


async def test_failed_turn_leaves_transcript_consistent() -> None:
    """A failed request must not append a half turn: only the user message is in history."""
    session = AnthropicProvider(client(lambda _: httpx2.Response(500, json={"type": "error", "error": {}})))
    s = session.open_session(system="S", tools=TOOLS)
    with pytest.raises(ProviderError):
        await s.send_user_text("q", max_output_tokens=100)
    assert [m["role"] for m in s.messages] == ["user"]  # type: ignore[attr-defined]


async def test_preflight_uses_models_api_and_fails_fast() -> None:
    ok = {
        "id": "claude-opus-5-5",
        "type": "model",
        "display_name": "Claude Opus 5.5",
        "created_at": "2026-11-01T00:00:00Z",
    }
    rec = Recorder(lambda _: httpx2.Response(200, json=ok))
    await AnthropicProvider(client(rec)).preflight()
    assert rec.requests[0].method == "GET" and rec.requests[0].url.path == "/v1/models/claude-opus-5-5"
    missing = AnthropicProvider(client(lambda _: httpx2.Response(404, json={"type": "error", "error": {}})))
    with pytest.raises(ProviderError) as exc:
        await missing.preflight()
    assert exc.value.code == "LLM_BAD_REQUEST"


def test_declined_attempt_without_model_is_priced_as_the_requested_model() -> None:
    """Review R3-08: an iteration with no `model` is the requested model, not the fallback that served."""
    from types import SimpleNamespace as NS

    from promoops.agent.providers.anthropic import usage_entries

    it = NS(type="message", model=None, input_tokens=100, output_tokens=0, cache_creation_input_tokens=0,
            cache_read_input_tokens=0)  # fmt: skip
    fb = NS(type="fallback_message", model=None, input_tokens=100, output_tokens=5, cache_creation_input_tokens=0,
            cache_read_input_tokens=0)  # fmt: skip
    message = NS(model="claude-opus-4-8", usage=NS(iterations=[it, fb]))
    assert [u.model for u in usage_entries(message, "claude-opus-5-5")] == [
        "claude-opus-5-5",
        "claude-opus-4-8",
    ]


def test_unpriced_models_are_refused_by_configuration_and_fable_is_priced() -> None:
    """Review R3-02: the cost budget needs a price for the configured model."""
    from decimal import Decimal

    from promoops.agent.config import AgentSettings
    from promoops.agent.pricing import estimate_cost
    from promoops.agent.types import UsageEntry

    with pytest.raises(ValueError, match="no pricing row"):
        AgentSettings(llm_model="claude-future-9")
    assert estimate_cost([UsageEntry("claude-fable-5-1", 1_000_000, 1_000_000)]).usd == Decimal("60.000000")
