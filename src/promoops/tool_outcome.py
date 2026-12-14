"""The result of one tool call, shared by the agent and the quoting workflow.

It lives outside both packages so that the quoting domain does not depend on the agent orchestrator
(review R7A-10).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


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
