"""Defence in depth: the tool function itself refuses to serve data without the scope, even if the
transport-level checks were misconfigured or removed. Uses the SDK's in-process client (no HTTP auth),
which is exactly the "mounted without auth" situation the in-tool check protects against."""

import asyncio
from contextlib import contextmanager
from typing import Any

import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver import MCPServer
from mcp.types import TextContent

from promoops.mcp_servers.inventory.server import InventoryToolDeps, register_tools


class ExplodingService:
    async def check_availability(self, query: Any) -> Any:
        raise AssertionError("service must not be reached without authorization")


class SpyRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


@contextmanager
def as_token(scopes: list[str]):  # type: ignore[no-untyped-def]
    token = AccessToken(token="t", client_id="c", scopes=scopes, subject="u")
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(reset)


@pytest.fixture
def server_and_recorder() -> tuple[MCPServer, SpyRecorder]:
    recorder = SpyRecorder()
    mcp = MCPServer("test-inventory")
    register_tools(
        mcp,
        InventoryToolDeps(service=ExplodingService(), recorder=recorder, tool_timeout_seconds=1),  # type: ignore[arg-type]
    )
    return mcp, recorder


def _text(result: Any) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


async def test_no_authenticated_principal_is_forbidden(
    server_and_recorder: tuple[MCPServer, SpyRecorder],
) -> None:
    mcp, recorder = server_and_recorder
    async with Client(mcp) as client:
        result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 1})
    assert result.is_error and "FORBIDDEN" in _text(result)
    assert recorder.calls[-1]["outcome"] == "forbidden"


async def test_principal_without_scope_is_forbidden(
    server_and_recorder: tuple[MCPServer, SpyRecorder],
) -> None:
    mcp, recorder = server_and_recorder
    with as_token(["orders:read"]):
        async with Client(mcp) as client:
            result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 1})
    assert result.is_error and "FORBIDDEN" in _text(result)
    assert recorder.calls[-1]["error_code"] == "FORBIDDEN"


async def test_internal_errors_are_opaque(server_and_recorder: tuple[MCPServer, SpyRecorder]) -> None:
    mcp, recorder = server_and_recorder
    with as_token(["inventory:read"]):
        async with Client(mcp) as client:
            result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 1})
    text = _text(result)
    assert result.is_error and "INTERNAL_ERROR" in text
    assert "AssertionError" not in text and "must not be reached" not in text
    assert recorder.calls[-1]["outcome"] == "internal_error"


class SlowService:
    async def check_availability(self, query: Any) -> Any:
        await asyncio.sleep(5)


async def test_timeout_maps_to_timeout_code() -> None:
    recorder = SpyRecorder()
    mcp = MCPServer("test-inventory-timeout")
    register_tools(
        mcp,
        InventoryToolDeps(service=SlowService(), recorder=recorder, tool_timeout_seconds=0.05),  # type: ignore[arg-type]
    )
    with as_token(["inventory:read"]):
        async with Client(mcp) as client:
            result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 1})
    assert result.is_error and "TIMEOUT:" in _text(result)
    assert recorder.calls[-1]["error_code"] == "TIMEOUT"


async def test_audit_recorder_fails_open_on_connection_errors() -> None:
    """Regression for review F-01: a refused DB connection raises OSError, not SQLAlchemyError."""
    from promoops.audit import ToolInvocationRecorder

    class RefusingSession:
        async def __aenter__(self) -> Any:
            raise ConnectionRefusedError("db down")

        async def __aexit__(self, *exc: object) -> None:
            return None

    recorder = ToolInvocationRecorder(lambda: RefusingSession(), "t")  # type: ignore[arg-type,return-value]
    await recorder.record(
        tool_name="t",
        subject=None,
        client_id=None,
        outcome="success",
        error_code=None,
        duration_ms=1,
        correlation_id=None,
        arguments={},
    )  # must not raise


async def test_audit_failure_does_not_change_tool_result(
    server_and_recorder: tuple[MCPServer, SpyRecorder],
) -> None:
    """With a real recorder whose DB is unreachable, the tool's own error code must survive (F-01)."""
    from promoops.audit import ToolInvocationRecorder

    class RefusingSession:
        async def __aenter__(self) -> Any:
            raise ConnectionRefusedError("db down")

        async def __aexit__(self, *exc: object) -> None:
            return None

    mcp = MCPServer("test-inventory-audit-down")
    register_tools(
        mcp,
        InventoryToolDeps(
            service=ExplodingService(),  # type: ignore[arg-type]
            recorder=ToolInvocationRecorder(lambda: RefusingSession(), "t"),  # type: ignore[arg-type,return-value]
            tool_timeout_seconds=1,
        ),
    )
    with as_token(["inventory:read"]):
        async with Client(mcp) as client:
            result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 1})
    assert "INTERNAL_ERROR:" in _text(result)


def test_client_error_parsing() -> None:
    from mcp.types import CallToolResult

    from promoops.clients.inventory_mcp import parse_tool_error

    def res(text: str) -> CallToolResult:
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)

    assert parse_tool_error(res("Error executing tool x: SKU_NOT_FOUND: nope")).code == "SKU_NOT_FOUND"
    assert parse_tool_error(res("1 validation error for checkArguments")).code == "INVALID_ARGUMENT"
    assert parse_tool_error(res("Error executing tool x")).code == "UNKNOWN_ERROR"
