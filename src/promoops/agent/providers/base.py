"""LLM provider protocol (ADR-0006, revised in Phase 3).

A provider opens a *session* that owns the transcript. The orchestrator sends user text or tool results and
receives a provider-neutral ModelTurn. Owning the transcript lets the Anthropic provider echo assistant
content (thinking and fallback blocks included) back unchanged, as preserved thinking requires, without the
orchestrator knowing that wire format.
"""

from collections.abc import Sequence
from typing import Literal, Protocol

from promoops.agent.types import ModelTurn, ToolResult, ToolSpec

ProviderMode = Literal["anthropic", "scripted"]


class ProviderError(Exception):
    """The provider could not produce a turn (HTTP failure after retries, bad response). Stable codes:
    LLM_RATE_LIMITED, LLM_UNAVAILABLE, LLM_AUTH, LLM_BAD_REQUEST, LLM_CONNECTION, LLM_ERROR."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class LLMSession(Protocol):
    async def send_user_text(self, text: str, *, max_output_tokens: int) -> ModelTurn: ...

    async def send_tool_results(
        self, results: Sequence[ToolResult], *, max_output_tokens: int
    ) -> ModelTurn: ...


class LLMProvider(Protocol):
    @property
    def mode(self) -> ProviderMode: ...

    @property
    def model(self) -> str: ...

    @property
    def label(self) -> str:
        """Human-readable provider label; the scripted provider's says 'simulated'."""
        ...

    def open_session(self, *, system: str, tools: Sequence[ToolSpec]) -> LLMSession: ...
