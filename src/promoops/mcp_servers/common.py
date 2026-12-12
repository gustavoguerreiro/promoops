"""Plumbing shared by every PromoOps MCP server: OAuth resource-server settings, the audited tool runner
(scope check, timeout, stable error mapping, audit) and the Streamable HTTP app with health routes.

Each server keeps its own tools and contracts; only the cross-cutting policy lives here so it is applied
identically everywhere.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypeVar

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from promoops import telemetry
from promoops.audit import Outcome, ToolInvocationRecorder
from promoops.errors import DomainError
from promoops.http_middleware import CorrelationIdMiddleware
from promoops.log import correlation_id_var
from promoops.security.scopes import InsufficientScopeError, require_scopes

logger = logging.getLogger(__name__)

T = TypeVar("T")


def resource_server_auth(*, issuer: str, resource: str, scope: str) -> AuthSettings:
    return AuthSettings(
        issuer_url=issuer,  # pydantic coerces str -> AnyHttpUrl
        resource_server_url=resource,
        required_scopes=[scope],
        validate_token_resource=True,
    )


def tool_error(code: str, message: str) -> ToolError:
    return ToolError(f"{code}: {message}")


class AuditedToolRunner:
    """Runs a tool body under the platform's policy. Every path through here is audited exactly once."""

    def __init__(self, recorder: ToolInvocationRecorder, *, timeout_seconds: float) -> None:
        self._recorder = recorder
        self._timeout = timeout_seconds

    async def run(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        required_scope: str,
        call: Callable[[], Awaitable[T]],
        result_code: Callable[[T], str | None] | None = None,
    ) -> T:
        """`result_code` lets a tool whose *successful* call reports a business state (e.g. an execution that
        ended EXECUTION_UNCERTAIN) record that state in the audit row's error_code (review R4c-06)."""
        access = get_access_token()
        started = time.perf_counter()
        outcome: Outcome = "success"
        error_code: str | None = None
        try:
            if access is None:
                # Only reachable if a server were mounted without auth; never serve data anonymously.
                raise InsufficientScopeError(frozenset({required_scope}))
            require_scopes(access.scopes, required_scope)
            with telemetry.span("mcp.tool", tool=tool_name):
                async with asyncio.timeout(self._timeout):
                    result = await call()
            if result_code is not None:
                error_code = result_code(result)
            return result
        except InsufficientScopeError:
            outcome, error_code = "forbidden", "FORBIDDEN"
            raise tool_error(error_code, f"token lacks required scope {required_scope}") from None
        except DomainError as exc:
            outcome, error_code = exc.audit_outcome, exc.code
            raise tool_error(exc.code, exc.message) from None
        except TimeoutError:
            outcome, error_code = "internal_error", "TIMEOUT"
            raise tool_error(error_code, "the operation timed out; retry later") from None
        except Exception:
            # Includes pydantic ValidationErrors raised while building *responses*: those are our (or an
            # upstream's) invariant failures, never the caller's fault, so they must not say INVALID_ARGUMENT
            # (review R2a-04). Caller-input problems arrive as InvalidArgumentError (a DomainError).
            # Deliberately broad: details go to the server log; the client gets an opaque code, so SQL,
            # hostnames, upstream payloads or stack traces never leak.
            logger.exception("tool_internal_error", extra={"tool": tool_name})
            outcome, error_code = "internal_error", "INTERNAL_ERROR"
            raise tool_error(
                error_code, f"unexpected failure (correlation_id={correlation_id_var.get()})"
            ) from None
        finally:
            duration_ms = int((time.perf_counter() - started) * 1000)
            telemetry.record_tool(telemetry.service_name(), tool_name, outcome, duration_ms / 1000)
            logger.info(
                "tool_invocation",
                extra={
                    "tool": tool_name,
                    "outcome": outcome,
                    "error_code": error_code,
                    "duration_ms": duration_ms,
                    "subject": access.subject if access else None,
                    "client_id": access.client_id if access else None,
                },
            )
            await self._recorder.record(
                tool_name=tool_name,
                subject=access.subject if access else None,
                client_id=access.client_id if access else None,
                outcome=outcome,
                error_code=error_code,
                duration_ms=duration_ms,
                correlation_id=correlation_id_var.get(),
                arguments=dict(arguments),
            )


def build_streamable_app(
    mcp: MCPServer,
    *,
    allowed_hosts: list[str],
    allowed_origins: list[str],
    session_factory: async_sessionmaker[AsyncSession],
) -> Starlette:
    app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        ),
    )

    async def live(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def ready(_: Request) -> JSONResponse:
        # Readiness covers our own dependencies only. Upstream systems (e.g. the ERP) are reported per call,
        # so an upstream outage does not pull this server out of rotation.
        try:
            async with asyncio.timeout(1.0), session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception:  # readiness must report, not raise
            logger.warning("readiness_check_failed", exc_info=True)
            return JSONResponse({"status": "not_ready", "checks": {"database": "error"}}, status_code=503)
        return JSONResponse({"status": "ready", "checks": {"database": "ok"}})

    app.router.routes.extend([Route("/health/live", live), Route("/health/ready", ready)])
    app.add_middleware(CorrelationIdMiddleware)
    telemetry.instrument_app(app, server_spans=False)
    return app
