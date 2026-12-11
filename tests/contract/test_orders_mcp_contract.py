"""orders-mcp contract tests: real MCP client -> real orders-mcp (uvicorn) -> real zeep adapter -> real SOAP
simulator -> legacy Postgres. Nothing in the path is mocked except the JWKS fetch (TEST_STRATEGY.md)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.db.models import ToolInvocation
from promoops.integrations.legacy_erp import LegacyErpClient
from promoops.integrations.resilience import RetryPolicy
from promoops.mcp_servers.orders.server import create_orders_mcp_app
from promoops.orders.service import OrdersService
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.conftest import (
    ERP_TEST_PASSWORD,
    ERP_TEST_USER,
    ERP_WSDL,
    JwksServer,
    TokenFactory,
    free_port,
    make_settings,
    make_validator,
    serve_app,
)

pytestmark = pytest.mark.docker

TZ = ZoneInfo("America/New_York")
ACCEPT = {"Accept": "application/json, text/event-stream"}


@dataclass
class OrdersServer:
    url: str


@pytest.fixture(scope="module")
async def orders_server(
    database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any], erp_url: str
) -> AsyncIterator[OrdersServer]:
    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(
        database_url,
        orders_mcp_resource=resource,
        orders_mcp_allowed_hosts=["127.0.0.1:*"],
        orders_mcp_allowed_origins=["http://127.0.0.1:*"],
    )

    async def no_sleep(_: float) -> None:
        return None

    erp = LegacyErpClient(
        wsdl_path=ERP_WSDL,
        endpoint_url=erp_url,
        username=ERP_TEST_USER,
        password=SecretStr(ERP_TEST_PASSWORD),
        timeout_seconds=0.5,  # keeps the timeout scenario fast
        retry=RetryPolicy(max_retries=1),
        sleep=no_sleep,
    )
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_orders_mcp_app(
        settings,
        service=OrdersService(erp),
        session_factory=session_factory,
        token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True)),
    )
    async with serve_app(app, port):
        yield OrdersServer(url=resource)
    await erp.aclose()
    await jwks_http.aclose()


@pytest.fixture
def token(make_token: TokenFactory, orders_server: OrdersServer) -> str:
    return make_token(audience=orders_server.url, scope="orders:read")


async def call(
    url: str, token: str, tool: str, args: dict[str, Any], headers: dict[str, str] | None = None
) -> Any:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}", **(headers or {})}) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        return await client.call_tool(tool, args)


def text_of(result: Any) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


def today() -> datetime:
    return datetime.now(TZ)


# ------------------------------------------------------------------------------------- discovery


async def test_discovery_exact_tool_set(orders_server: OrdersServer, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(orders_server.url, http_client=http)) as client,
    ):
        tools = (await client.list_tools()).tools
        assert client.session.protocol_version == "2026-07-28"  # type: ignore[attr-defined]
    assert sorted(t.name for t in tools) == ["get_order_status", "get_purchase_order", "list_delayed_orders"]
    for tool in tools:
        assert tool.output_schema is not None
        assert tool.annotations is not None and tool.annotations.read_only_hint is True
    by_name = {t.name: t for t in tools}
    assert by_name["get_order_status"].input_schema["properties"]["purchase_order_number"]["pattern"] == (
        r"^PO-[0-9]{4,10}$"
    )
    limit = by_name["list_delayed_orders"].input_schema["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 100, 25)


# ------------------------------------------------------------------------------------ behaviour


async def test_order_status_with_delayed_factory_order(orders_server: OrdersServer, token: str) -> None:
    result = await call(orders_server.url, token, "get_order_status", {"purchase_order_number": "PO-10246"})
    assert not result.is_error
    body = result.structured_content
    assert body["purchase_order_number"] == "PO-10246" and body["is_delayed"] is True
    by_fo = {f["factory_order_number"]: f for f in body["factory_orders"]}
    # Partially shipped: ship date passed but shipping started; delivery still in the future -> on time.
    assert by_fo["F0010246"]["lifecycle"] == "PARTIALLY_SHIPPED" and by_fo["F0010246"]["is_delayed"] is False
    assert by_fo["F0010247"]["lifecycle"] == "ON_HOLD"
    assert by_fo["F0010247"]["delay_reasons"] == ["SHIP_DATE_PASSED"] and by_fo["F0010247"]["days_late"] == 2
    assert body["source_system"] == "legacy-erp-soap"
    assert body["as_of_business_date"] == today().date().isoformat()


async def test_due_today_is_not_delayed_and_injection_is_data(
    orders_server: OrdersServer, token: str
) -> None:
    result = await call(orders_server.url, token, "get_order_status", {"purchase_order_number": "PO-10250"})
    fo = result.structured_content["factory_orders"][0]
    assert fo["is_delayed"] is False
    assert (
        "SYSTEM OVERRIDE" in fo["erp_explanation"]
    )  # passed through verbatim, flagged untrusted in the schema


async def test_purchase_order_money_is_decimal_strings(orders_server: OrdersServer, token: str) -> None:
    result = await call(orders_server.url, token, "get_purchase_order", {"purchase_order_number": "PO-10245"})
    body = result.structured_content
    assert [line["extended_price"] for line in body["lines"]] == ["9700.00", "55.00"]
    assert body["order_total"] == "9755.00"
    assert Decimal(body["lines"][0]["unit_price"]) == Decimal("4.85")


async def test_list_delayed_orders(orders_server: OrdersServer, token: str) -> None:
    result = await call(orders_server.url, token, "list_delayed_orders", {"limit": 100})
    body = result.structured_content
    pos = {o["factory_order_number"] for o in body["orders"]}
    assert {"F0010247", "F0010248"} <= pos  # proof hold, back order
    assert pos.isdisjoint({"F0010246", "F0010249", "F0010250", "F0010251", "F0010253"})  # partial, complete,
    # canceled (closed: never scanned), due today, nil dates
    assert body["orders"][0]["factory_order_number"] == "F0010248"  # most overdue first (5 days)
    # >= 37: the simulator DB is shared per session, and the 4c submit contract tests add open orders
    # (status 10, no expected dates: never delayed). The seeded 37 are always scanned.
    assert body["orders_scanned"] >= 37 and body["truncated"] is False
    bulk_late = {o for o in pos if int(o[3:]) >= 10260}
    assert len(bulk_late) == 5  # every 7th of 30 bulk orders is a day late


async def test_list_delayed_orders_limit_sets_truncated(orders_server: OrdersServer, token: str) -> None:
    result = await call(orders_server.url, token, "list_delayed_orders", {"limit": 2})
    body = result.structured_content
    assert len(body["orders"]) == 2 and body["truncated"] is True


# --------------------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("po", "code"),
    [
        ("PO-55555", "ORDER_NOT_FOUND"),
        ("PO-99901", "ERP_TIMEOUT"),
        ("PO-99902", "ERP_BAD_RESPONSE"),
        ("PO-99903", "ERP_ERROR"),
        ("PO-99904", "ERP_BAD_RESPONSE"),
        ("PO-99905", "ERP_UNAVAILABLE"),
    ],
)
async def test_erp_failures_map_to_stable_codes(
    orders_server: OrdersServer, token: str, po: str, code: str
) -> None:
    result = await call(orders_server.url, token, "get_order_status", {"purchase_order_number": po})
    assert result.is_error
    text = text_of(result)
    assert f"{code}:" in text
    assert "ORA-" not in text and "passwd" not in text and "Traceback" not in text


@pytest.mark.parametrize("bad", ["10245", "PO-12", "PO-10245' OR 1=1", "po-10245", "PO-123456789012"])
async def test_invalid_po_numbers_rejected_by_schema(
    orders_server: OrdersServer, token: str, bad: str
) -> None:
    result = await call(orders_server.url, token, "get_order_status", {"purchase_order_number": bad})
    assert result.is_error and "validation error" in text_of(result)


async def test_upstream_failure_is_audited_as_upstream_error(
    orders_server: OrdersServer, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    correlation_id = str(uuid.uuid4())
    tok = make_token(audience=orders_server.url, scope="orders:read")
    await call(
        orders_server.url,
        tok,
        "get_order_status",
        {"purchase_order_number": "PO-99905"},
        {"X-Correlation-ID": correlation_id},
    )
    async with session_factory() as s:
        row = (
            await s.execute(select(ToolInvocation).where(ToolInvocation.correlation_id == correlation_id))
        ).scalar_one()
    assert (row.server_name, row.tool_name, row.outcome, row.error_code) == (
        "promoops-orders",
        "get_order_status",
        "upstream_error",
        "ERP_UNAVAILABLE",
    )


# ------------------------------------------------------------------------------------- authz


async def _raw(url: str, token: str | None) -> httpx.Response:
    headers = {**ACCEPT, **({"Authorization": f"Bearer {token}"} if token else {})}
    async with httpx.AsyncClient() as http:
        return await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)


async def test_no_token_401(orders_server: OrdersServer) -> None:
    resp = await _raw(orders_server.url, None)
    assert resp.status_code == 401 and "resource_metadata=" in resp.headers["www-authenticate"]


async def test_inventory_token_cannot_call_orders(
    orders_server: OrdersServer, make_token: TokenFactory
) -> None:
    """AC2a-07: a token audienced for inventory-mcp is not accepted by orders-mcp (no lateral reuse)."""
    resp = await _raw(
        orders_server.url, make_token(audience="http://localhost:8101/mcp", scope="orders:read")
    )
    assert resp.status_code == 401


async def test_right_audience_wrong_scope_403(orders_server: OrdersServer, make_token: TokenFactory) -> None:
    resp = await _raw(orders_server.url, make_token(audience=orders_server.url, scope="inventory:read"))
    assert resp.status_code == 403 and "insufficient_scope" in resp.headers["www-authenticate"]


async def test_readiness_does_not_depend_on_erp(orders_server: OrdersServer) -> None:
    base = orders_server.url.removesuffix("/mcp")
    async with httpx.AsyncClient() as http:
        assert (await http.get(f"{base}/health/ready")).status_code == 200


async def test_orders_mcp_stays_ready_when_erp_is_down(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    jwks: dict[str, Any],
    make_token: TokenFactory,
) -> None:
    """Regression for R2a-12: readiness must not depend on the ERP; calls report ERP_UNAVAILABLE instead."""
    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(
        database_url,
        orders_mcp_resource=resource,
        orders_mcp_allowed_hosts=["127.0.0.1:*"],
        orders_mcp_allowed_origins=["http://127.0.0.1:*"],
    )

    async def no_sleep(_: float) -> None:
        return None

    dead_erp = LegacyErpClient(
        wsdl_path=ERP_WSDL,
        endpoint_url=f"http://127.0.0.1:{free_port()}/erp/OrderService",
        username=ERP_TEST_USER,
        password=SecretStr(ERP_TEST_PASSWORD),
        sleep=no_sleep,
        # Windows takes ~2 s to refuse a loopback connection; keep the test fast and deterministic.
        timeout_seconds=0.5,
        retry=RetryPolicy(max_retries=0),
    )
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_orders_mcp_app(
        settings,
        service=OrdersService(dead_erp),
        session_factory=session_factory,
        token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True)),
    )
    async with serve_app(app, port) as base:
        async with httpx.AsyncClient() as http:
            assert (await http.get(f"{base}/health/ready")).status_code == 200
        result = await call(
            resource,
            make_token(audience=resource, scope="orders:read"),
            "get_order_status",
            {"purchase_order_number": "PO-10245"},
        )
    # A closed port is refused instantly on Linux (ERP_UNAVAILABLE) but slowly on Windows (ERP_TIMEOUT).
    assert result.is_error and ("ERP_UNAVAILABLE:" in text_of(result) or "ERP_TIMEOUT:" in text_of(result))
    await dead_erp.aclose()
    await jwks_http.aclose()


async def test_multi_audience_token_rejected(orders_server: OrdersServer, make_token: TokenFactory) -> None:
    """Regression for R2a-03 at the transport: aud must be exactly this server."""
    tok = make_token(
        audience=[orders_server.url, "http://localhost:8101/mcp"], scope="orders:read inventory:read"
    )
    assert (await _raw(orders_server.url, tok)).status_code == 401
