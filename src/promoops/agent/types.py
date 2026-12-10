"""Provider-neutral types exchanged between the orchestrator, the providers and the toolbox (spec 3).

The orchestrator never sees provider wire formats. Providers own their transcript (ADR-0006, revised):
Anthropic requires assistant content, thinking blocks included, to be echoed back unchanged.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

# Why a model turn ended, normalised across providers.
TurnStop = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the model sees it: namespaced name, description, JSON Schema for its input."""

    name: str
    description: str
    input_schema: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """What goes back to the model for one ToolCall. `content` is JSON text (data, never instructions)."""

    call_id: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class UsageEntry:
    """Token usage of one model attempt. Several entries per turn when a refusal fallback ran."""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True)
class ModelTurn:
    stop: TurnStop
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: tuple[UsageEntry, ...] = ()
    served_by: str = ""  # model that produced the turn (may differ from the requested one after a fallback)
    raw_stop_reason: str = ""


@dataclass(frozen=True)
class ToolOutcome:
    """Result of executing one tool call (MCP or workflow)."""

    ok: bool
    data: Mapping[str, Any] | None = None  # structured output on success
    error_code: str | None = None
    message: str = ""
    server: str = ""
    tool: str = ""
    duration_ms: int = 0
