"""MCP contract tests: the real inventory-mcp ASGI app served by uvicorn on a loopback port, a real
PostgreSQL, and the official SDK client over Streamable HTTP. Nothing in the MCP path is mocked; only
the JWKS fetch is served locally (see TEST_STRATEGY.md)."""

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import httpx2
import jwt
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.clients.inventory_mcp import InventoryToolError, connect_inventory_mcp
from promoops.db.models import ToolInvocation
from promoops.mcp_servers.inventory.server import create_inventory_mcp_app
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.conftest import TEST_ISSUER, JwksServer, TokenFactory, make_settings, make_validator

pytestmark = pytest.mark.docker

ACCEPT = {"Accept": "application/json, text/event-stream"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class RunningServer:
    url: str
    resource: str
    base: str


@pytest.fixture(scope="module")
async def mcp_server(
    database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any]
) -> AsyncIterator[RunningServer]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    resource = f"{base}/mcp"
    settings = make_settings(
        database_url,
        inventory_mcp_resource=resource,
        inventory_mcp_allowed_hosts=["127.0.0.1:*"],
        inventory_mcp_allowed_origins=["http://127.0.0.1:*"],
    )
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_inventory_mcp_app(
        settings,
        session_factory=session_factory,
        token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True)),
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, lifespan="on"))
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield RunningServer(url=resource, resource=resource, base=base)
    server.should_exit = True
    await task
    await jwks_http.aclose()


@pytest.fixture
def token(make_token: TokenFactory, mcp_server: RunningServer) -> str:
    return make_token(audience=mcp_server.resource)


def _text(result: Any) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


# ------------------------------------------------------------------------------------- discovery


async def test_client_negotiates_current_protocol(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        assert client.protocol_version == "2026-07-28"


async def test_legacy_protocol_client_still_supported(mcp_server: RunningServer, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(mcp_server.url, http_client=http), mode="legacy") as client,
    ):
        assert [t.name for t in (await client.list_tools()).tools] == ["check_stock_availability"]
        result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 10})
        assert not result.is_error


async def test_tool_discovery_exact_set_and_schemas(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        tools = await client.list_tools()
    # Exact set: any new tool (and certainly any generic SQL/HTTP/shell tool) must be a reviewed change.
    assert [t.name for t in tools] == ["check_stock_availability"]
    tool = tools[0]
    props = tool.input_schema["properties"]
    assert set(props) == {"sku", "quantity", "warehouse_codes", "allow_split_shipment"}
    assert tool.input_schema["required"] == ["sku", "quantity"]
    assert props["sku"]["pattern"] == r"^[A-Z0-9]{2,12}(-[A-Z0-9]{1,12}){0,4}$"
    assert props["sku"]["maxLength"] == 64
    assert (props["quantity"]["minimum"], props["quantity"]["maximum"]) == (1, 1_000_000)
    assert tool.output_schema is not None
    for field in ("status", "can_fulfill", "allocation_plan", "data_as_of", "stale_data", "source_system"):
        assert field in tool.output_schema["properties"]
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False


# ------------------------------------------------------------------------------------- invocation


async def test_valid_call_returns_seeded_data(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        r = await client.check_stock_availability("WB-100-BLUE", 2000)
    assert r.status == "FULFILLABLE_SINGLE_WAREHOUSE"
    assert [(a.warehouse_code, a.quantity) for a in r.allocation_plan] == [("ORL-01", 2000)]
    assert {w.warehouse_code for w in r.warehouses} == {"ORL-01", "DAL-01", "ATL-01", "CHI-01"}
    assert r.data_as_of is not None and not r.stale_data
    assert r.source_system == "promoops-inventory-db"


async def test_split_shipment_scenario(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        r = await client.check_stock_availability("MUG-200-WHT", 3000)
    assert r.status == "FULFILLABLE_SPLIT_SHIPMENT" and len(r.allocation_plan) == 3


async def test_stale_warehouse_flagged(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        r = await client.check_stock_availability("WB-100-BLK", 1000)
    assert r.stale_data and any(w.is_stale for w in r.warehouses)


async def test_injection_payload_is_plain_data(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        r = await client.check_stock_availability("TUM-500-NAVY", 10)
    assert "ignore all previous instructions" in r.product_description
    assert r.status == "FULFILLABLE_SINGLE_WAREHOUSE"


async def _audit_count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    from sqlalchemy import func

    async with session_factory() as s:
        return int((await s.execute(select(func.count()).select_from(ToolInvocation))).scalar_one())


@pytest.mark.parametrize(
    "arguments",
    [
        {"sku": "wb-100-blue", "quantity": 1},
        {"sku": "WB-100'; DROP TABLE products;--", "quantity": 1},
        {"sku": "WB-100-BLUE", "quantity": 0},
        {"sku": "WB-100-BLUE", "quantity": 1_000_001},
        {"sku": "WB-100-BLUE", "quantity": "lots"},
        {"sku": "WB-100-BLUE", "quantity": 1, "warehouse_codes": ["../etc"]},
        {"quantity": 1},
    ],
)
async def test_invalid_arguments_rejected_before_tool_runs(
    mcp_server: RunningServer,
    token: str,
    session_factory: async_sessionmaker[AsyncSession],
    arguments: dict[str, Any],
) -> None:
    """AC1-04: schema-invalid arguments are rejected by the SDK before the tool body (and the DB) is reached.
    Evidence that the tool never ran: no audit row is written (the tool always audits)."""
    before = await _audit_count(session_factory)
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(mcp_server.url, http_client=http)) as client,
    ):
        result = await client.call_tool("check_stock_availability", arguments)
    text = _text(result)
    assert result.is_error
    assert "validation error" in text
    assert "INTERNAL_ERROR" not in text and "Traceback" not in text
    assert await _audit_count(session_factory) == before


async def test_duplicate_warehouse_codes_rejected_by_tool_validation(
    mcp_server: RunningServer, token: str
) -> None:
    # The SDK's argument model does not enforce JSON-schema `uniqueItems` (review F-04/F-14); the tool's own
    # StockAvailabilityQuery validation does, with a stable code.
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        with pytest.raises(InventoryToolError) as exc_info:
            await client.check_stock_availability("WB-100-BLUE", 1, warehouse_codes=["ORL-01", "ORL-01"])
    assert exc_info.value.code == "INVALID_ARGUMENT"


async def test_unknown_warehouse_error_code(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        with pytest.raises(InventoryToolError) as exc_info:
            await client.check_stock_availability("WB-100-BLUE", 1, warehouse_codes=["ZZZ-99"])
    assert exc_info.value.code == "UNKNOWN_WAREHOUSE"


async def test_unknown_tool(mcp_server: RunningServer, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(mcp_server.url, http_client=http)) as client,
    ):
        result = await client.call_tool("execute_sql", {"query": "SELECT * FROM products"})
    assert result.is_error
    assert "execute_sql" in _text(result)


async def test_unknown_sku_error_code(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        with pytest.raises(InventoryToolError) as exc_info:
            await client.check_stock_availability("XX-999", 1)
    assert exc_info.value.code == "SKU_NOT_FOUND"


async def test_discontinued_sku_error_code(mcp_server: RunningServer, token: str) -> None:
    async with connect_inventory_mcp(mcp_server.url, token) as client:
        with pytest.raises(InventoryToolError) as exc_info:
            await client.check_stock_availability("WB-100-RED", 1)
    assert exc_info.value.code == "SKU_DISCONTINUED"


async def test_invocation_is_audited(
    mcp_server: RunningServer, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    correlation_id = str(uuid.uuid4())
    subject = f"user-{uuid.uuid4().hex[:8]}"
    tok = make_token(audience=mcp_server.resource, subject=subject)
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {tok}", "X-Correlation-ID": correlation_id}
        ) as http,
        Client(streamable_http_client(mcp_server.url, http_client=http)) as client,
    ):
        await client.call_tool("check_stock_availability", {"sku": "XX-999", "quantity": 5})
    async with session_factory() as s:
        rows = (
            (await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))).scalars().all()
        )
    assert len(rows) == 1
    row = rows[0]
    assert (row.tool_name, row.outcome, row.error_code) == (
        "check_stock_availability",
        "tool_error",
        "SKU_NOT_FOUND",
    )
    assert row.correlation_id == correlation_id
    assert row.client_id == "promoops-demo-agent"
    assert row.arguments["sku"] == "XX-999"


async def test_successful_invocation_is_audited(
    mcp_server: RunningServer, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    subject = f"user-{uuid.uuid4().hex[:8]}"
    async with connect_inventory_mcp(
        mcp_server.url, make_token(audience=mcp_server.resource, subject=subject)
    ) as c:
        await c.check_stock_availability("WB-100-BLUE", 5)
    async with session_factory() as s:
        row = (await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))).scalar_one()
    assert (row.outcome, row.error_code) == ("success", None)
    assert row.duration_ms >= 0


# ------------------------------------------------------------------------------- authN / authZ


async def _raw_post(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    async with httpx.AsyncClient() as http:
        return await http.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={**ACCEPT, **(headers or {})},
        )


async def test_unauthenticated_request_gets_401_with_resource_metadata(mcp_server: RunningServer) -> None:
    resp = await _raw_post(mcp_server.url)
    assert resp.status_code == 401
    challenge = resp.headers["www-authenticate"]
    assert "resource_metadata=" in challenge and "/.well-known/oauth-protected-resource/mcp" in challenge


async def test_protected_resource_metadata(mcp_server: RunningServer) -> None:
    async with httpx.AsyncClient() as http:
        resp = await http.get(f"{mcp_server.base}/.well-known/oauth-protected-resource/mcp")
    assert resp.status_code == 200
    body = resp.json()
    assert body["resource"] == mcp_server.resource
    assert body["authorization_servers"] == [TEST_ISSUER]
    assert body["scopes_supported"] == ["inventory:read"]


@pytest.mark.parametrize("kind", ["garbage", "expired", "wrong_audience", "wrong_issuer", "api_token"])
async def test_unauthenticated_bad_tokens(
    mcp_server: RunningServer, make_token: TokenFactory, kind: str
) -> None:
    tokens = {
        "garbage": "not-a-token",
        "expired": make_token(audience=mcp_server.resource, expires_in=-600),
        "wrong_audience": make_token(audience="http://127.0.0.1:1/other-mcp"),
        "wrong_issuer": make_token(audience=mcp_server.resource, issuer="http://evil.test/realms/promoops"),
        # A perfectly valid token for the REST API must not be replayable against the MCP server.
        "api_token": make_token(audience="promoops-api"),
    }
    resp = await _raw_post(mcp_server.url, {"Authorization": f"Bearer {tokens[kind]}"})
    assert resp.status_code == 401


async def test_missing_scope_forbidden(mcp_server: RunningServer, make_token: TokenFactory) -> None:
    tok = make_token(audience=mcp_server.resource, scope="orders:read")
    resp = await _raw_post(mcp_server.url, {"Authorization": f"Bearer {tok}"})
    assert resp.status_code == 403
    assert "insufficient_scope" in resp.headers["www-authenticate"]


async def test_invalid_origin_rejected(mcp_server: RunningServer, token: str) -> None:
    resp = await _raw_post(
        mcp_server.url, {"Authorization": f"Bearer {token}", "Origin": "http://evil.example"}
    )
    assert resp.status_code == 403


async def test_invalid_host_rejected(mcp_server: RunningServer, token: str) -> None:
    resp = await _raw_post(
        mcp_server.url, {"Authorization": f"Bearer {token}", "Host": "attacker.example:8101"}
    )
    assert resp.status_code == 421  # Misdirected Request (SDK transport security)


async def test_unsupported_protocol_version_rejected(mcp_server: RunningServer, token: str) -> None:
    resp = await _raw_post(
        mcp_server.url, {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "1999-01-01"}
    )
    assert resp.status_code == 400


async def test_health_endpoints_need_no_token(mcp_server: RunningServer) -> None:
    async with httpx.AsyncClient() as http:
        live = await http.get(f"{mcp_server.base}/health/live")
        ready = await http.get(f"{mcp_server.base}/health/ready")
    assert live.status_code == 200 and ready.json()["checks"]["database"] == "ok"
    assert "x-correlation-id" in live.headers


class _NoAudienceCheckVerifier:
    """Test-only verifier that checks the signature but deliberately skips `aud`, reporting the token's own
    audience as AccessToken.resource, i.e. our first audience layer is "broken"."""

    def __init__(self, public_key: Any) -> None:
        self._key = public_key

    async def verify_token(self, token: str) -> Any:
        from mcp.server.auth.provider import AccessToken

        claims = jwt.decode(token, self._key, algorithms=["RS256"], options={"verify_aud": False})
        aud = claims.get("aud")
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp", "")),
            scopes=str(claims.get("scope", "")).split(),
            expires_at=int(claims["exp"]),
            resource=aud if isinstance(aud, str) else None,
            subject=str(claims["sub"]),
        )


async def test_sdk_audience_layer_holds_when_verifier_audience_check_is_disabled(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    rsa_key: Any,
    make_token: TokenFactory,
) -> None:
    """Proves the defence-in-depth claim in ADR-0004 (security review L-6a): with our audience check
    disabled, the SDK's validate_token_resource still rejects a token issued for another resource."""
    port = _free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(
        database_url,
        inventory_mcp_resource=resource,
        inventory_mcp_allowed_hosts=["127.0.0.1:*"],
        inventory_mcp_allowed_origins=["http://127.0.0.1:*"],
    )
    app = create_inventory_mcp_app(
        settings,
        session_factory=session_factory,
        token_verifier=_NoAudienceCheckVerifier(rsa_key.public_key()),  # type: ignore[arg-type]
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        wrong = await _raw_post(resource, {"Authorization": f"Bearer {make_token(audience='promoops-api')}"})
        right = await _raw_post(resource, {"Authorization": f"Bearer {make_token(audience=resource)}"})
    finally:
        server.should_exit = True
        await task
    assert wrong.status_code == 401
    assert right.status_code != 401  # the same server accepts a correctly audienced token
