"""Durable record of MCP tool invocations.

Read-only tools record *after* the call in a separate transaction and fail open: if the audit insert
fails, the error is logged and the read result is still returned. Sensitive write tools (Phase 4) must
instead write their audit event in the same transaction as the state change (fail closed).
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import ToolInvocation

logger = logging.getLogger(__name__)

Outcome = Literal["success", "tool_error", "upstream_error", "forbidden", "internal_error"]
_MAX_STRING = 128


def sanitize_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Keep audit rows small and free of oversized or nested untrusted payloads."""

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return value[:_MAX_STRING]
        if isinstance(value, bool | int | float) or value is None:
            return value
        if isinstance(value, list):
            return [clean(v) for v in value[:20]]
        return str(value)[:_MAX_STRING]

    return {str(k)[:64]: clean(v) for k, v in arguments.items()}


class ToolInvocationRecorder:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        server_name: str,
        *,
        timeout_seconds: float = 2.0,
    ) -> None:
        self._session_factory = session_factory
        self._server_name = server_name
        self._timeout_seconds = timeout_seconds

    async def record(
        self,
        *,
        tool_name: str,
        subject: str | None,
        client_id: str | None,
        outcome: Outcome,
        error_code: str | None,
        duration_ms: int,
        correlation_id: str | None,
        arguments: dict[str, Any],
    ) -> None:
        row = ToolInvocation(
            occurred_at=datetime.now(UTC),
            server_name=self._server_name,
            tool_name=tool_name,
            subject=subject,
            client_id=client_id,
            outcome=outcome,
            error_code=error_code,
            duration_ms=duration_ms,
            correlation_id=correlation_id,
            arguments=sanitize_arguments(arguments),
        )
        try:
            # Bounded, so a saturated pool or a dead database cannot stretch the tool's latency.
            async with asyncio.timeout(self._timeout_seconds):
                async with self._session_factory() as session, session.begin():
                    session.add(row)
        except Exception as exc:  # noqa: BLE001
            # Deliberately broad: connection failures surface as OSError/ConnectionRefusedError, not as
            # SQLAlchemyError (review finding F-01). Fail-open must hold for every failure mode.
            logger.error("audit_write_failed", extra={"tool": tool_name, "error_type": type(exc).__name__})
