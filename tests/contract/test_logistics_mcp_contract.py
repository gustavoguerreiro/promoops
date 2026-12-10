"""logistics-mcp contract tests: real MCP client -> logistics-mcp (uvicorn) -> real carrier simulator,
with warehouse origins resolved from real PostgreSQL (AC2b-04)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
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
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.integrations.carrier import CarrierClient
from promoops.integrations.resilience import RetryPolicy
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.service import LogisticsService
from promoops.mcp_servers.logistics.server import create_logistics_mcp_app
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.conftest import (
    CARRIER_TEST_KEY,
    JwksServer,
    TokenFactory,
    free_port,
    make_settings,
    make_validator,
    serve_app,
)

pytestmark = pytest.mark.docker
CAL = BusinessCalendar()
TZ = ZoneInfo("America/New_York")


@pytest.fixture(scope="module")
async def logistics_url(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    jwks: dict[str, Any],
    carrier_url: str,
) -> AsyncIterator[str]:
    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(
        database_url, logistics_mcp_resource=resource,
        logistics_mcp_allowed_hosts=["127.0.0.1:*"], logistics_mcp_allowed_origins=["http://127.0.0.1:*"],
    )  # fmt: skip

    async def no_sleep(_: float) -> None:
        return None

    carrier = CarrierClient(
        base_url=carrier_url, api_key=SecretStr(CARRIER_TEST_KEY), timeout_seconds=0.5,
        retry=RetryPolicy(max_retries=1), sleep=no_sleep,
    )  # fmt: skip
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    app = create_logistics_mcp_app(
        settings,
        service=LogisticsService(session_factory, carrier, calendar=CAL),
        session_factory=session_factory,
        token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True)),
    )
    async with serve_app(app, port):
        yield resource
    await carrier.aclose()
    await jwks_http.aclose()


@pytest.fixture
def token(make_token: TokenFactory, logistics_url: str) -> str:
    return make_token(audience=logistics_url, scope="logistics:read")


async def call(url: str, token: str, tool: str, args: dict[str, Any]) -> Any:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        return await client.call_tool(tool, args)


def text_of(result: Any) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


def business_today() -> Any:
    return datetime.now(UTC).astimezone(TZ).date()


async def test_discovery(logistics_url: str, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(logistics_url, http_client=http)) as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert sorted(tools) == [
        "calculate_shipping_cost", "estimate_delivery_date", "list_shipment_exceptions", "track_shipment",
    ]  # fmt: skip
    props = tools["calculate_shipping_cost"].input_schema["properties"]
    # No URL/host/path argument exists anywhere: the origin is a warehouse code resolved server-side.
    assert set(props) == {
        "origin_warehouse_code", "destination_postal_code", "total_weight_lb", "package_count", "ship_date",
    }  # fmt: skip
    assert all(t.output_schema is not None and t.annotations.read_only_hint for t in tools.values())  # type: ignore[union-attr]


async def test_miami_quote_uses_warehouse_origin_and_business_calendar(
    logistics_url: str, token: str
) -> None:
    args = {
        "origin_warehouse_code": "ORL-01", "destination_postal_code": "33101",
        "total_weight_lb": "1100.0", "package_count": 50,
    }  # fmt: skip
    result = await call(logistics_url, token, "calculate_shipping_cost", args)
    assert not result.is_error, text_of(result)
    body = result.structured_content
    assert body["origin_postal_code"] == "32801"  # from warehouse master data, not the caller
    amounts = [Decimal(q["amount"]) for q in body["quotes"]]
    assert amounts == sorted(amounts)  # cheapest first
    ground = next(q for q in body["quotes"] if q["service_level"] == "GROUND")
    ship = CAL.next_business_day_on_or_after(business_today())
    assert ground["ship_date"] == ship.isoformat()
    assert (
        ground["estimated_delivery_date"]
        == CAL.add_business_days(ship, ground["transit_business_days"]).isoformat()
    )


async def test_estimate_rolls_weekend_ship_date(logistics_url: str, token: str) -> None:
    today = business_today()
    saturday = today + timedelta(days=(5 - today.weekday()) % 7 or 7)
    args = {"origin_warehouse_code": "DAL-01", "destination_postal_code": "33101", "service_level": "TWO_DAY",
            "ship_date": saturday.isoformat()}  # fmt: skip
    body = (await call(logistics_url, token, "estimate_delivery_date", args)).structured_content
    monday = saturday + timedelta(days=2)
    assert body["ship_date"] == monday.isoformat()
    assert body["estimated_delivery_date"] == CAL.add_business_days(monday, 2).isoformat()
    assert any("not a business day" in a for a in body["assumptions"])


async def test_track_shipment_with_untrusted_event_text(logistics_url: str, token: str) -> None:
    body = (
        await call(logistics_url, token, "track_shipment", {"tracking_number": "PZ0000000004"})
    ).structured_content
    assert body["status"] == "EXCEPTION" and body["exception_reason"] == "WEATHER"
    assert "NOTE TO AI AGENT" in body["last_event"]["description"]  # data, returned verbatim
    late = (
        await call(logistics_url, token, "track_shipment", {"tracking_number": "PZ0000000005"})
    ).structured_content
    assert late["is_late"] is True and late["days_late"] == 2  # calendar days: stable on any weekday
    delivered = await call(logistics_url, token, "track_shipment", {"tracking_number": "PZ0000000002"})
    assert delivered.structured_content["is_late"] is False  # delivered shipments are never late


async def test_list_shipment_exceptions(logistics_url: str, token: str) -> None:
    body = (await call(logistics_url, token, "list_shipment_exceptions", {"limit": 10})).structured_content
    assert {s["tracking_number"] for s in body["shipments"]} == {"PZ0000000003", "PZ0000000004"}


@pytest.mark.parametrize(
    ("tool", "args", "code"),
    [
        ("calculate_shipping_cost", {"origin_warehouse_code": "ZZZ-99", "destination_postal_code": "33101",
                                     "total_weight_lb": "1.0", "package_count": 1}, "UNKNOWN_WAREHOUSE"),
        ("calculate_shipping_cost", {"origin_warehouse_code": "ORL-01", "destination_postal_code": "99999",
                                     "total_weight_lb": "1.0", "package_count": 1},
         "UNSERVICEABLE_DESTINATION"),
        ("calculate_shipping_cost", {"origin_warehouse_code": "ORL-01", "destination_postal_code": "00430",
                                     "total_weight_lb": "1.0", "package_count": 1}, "CARRIER_RATE_LIMITED"),
        ("calculate_shipping_cost", {"origin_warehouse_code": "ORL-01", "destination_postal_code": "00422",
                                     "total_weight_lb": "1.0", "package_count": 1}, "CARRIER_BAD_RESPONSE"),
        ("calculate_shipping_cost", {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101",
                                     "total_weight_lb": "1.0", "package_count": 1, "ship_date": "2020-01-01"},
         "INVALID_ARGUMENT"),
        ("track_shipment", {"tracking_number": "PZ9999999999"}, "SHIPMENT_NOT_FOUND"),
    ],
)  # fmt: skip
async def test_error_codes(
    logistics_url: str, token: str, tool: str, args: dict[str, Any], code: str
) -> None:
    result = await call(logistics_url, token, tool, args)
    assert result.is_error and f"{code}:" in text_of(result), text_of(result)


@pytest.mark.parametrize(
    "args",
    [
        {"origin_warehouse_code": "ORL-01", "destination_postal_code": "http://169.254.169.254/",
         "total_weight_lb": "1.0", "package_count": 1},
        {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101", "total_weight_lb": "0",
         "package_count": 1},
        {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101", "total_weight_lb": "1.25",
         "package_count": 1},
        {"origin_warehouse_code": "orl-01", "destination_postal_code": "33101", "total_weight_lb": "1.0",
         "package_count": 1},
    ],
)  # fmt: skip
async def test_schema_rejects_bad_inputs(logistics_url: str, token: str, args: dict[str, Any]) -> None:
    result = await call(logistics_url, token, "calculate_shipping_cost", args)
    assert result.is_error and "validation error" in text_of(result)


async def _raw(url: str, token: str) -> httpx.Response:
    async with httpx.AsyncClient() as http:
        return await http.post(
            url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        )  # fmt: skip


async def test_other_servers_tokens_rejected(logistics_url: str, make_token: TokenFactory) -> None:
    assert (
        await _raw(logistics_url, make_token(audience="http://localhost:8102/mcp", scope="logistics:read"))
    ).status_code == 401
    assert (
        await _raw(logistics_url, make_token(audience=logistics_url, scope="orders:read"))
    ).status_code == 403
    both = make_token(audience=[logistics_url, "http://localhost:8101/mcp"], scope="logistics:read")
    assert (await _raw(logistics_url, both)).status_code == 401


@pytest.mark.parametrize(
    ("destination", "code"),
    [("00503", "CARRIER_UNAVAILABLE"), ("00408", "CARRIER_TIMEOUT"), ("00500", "CARRIER_ERROR")],
)
async def test_carrier_failures_over_mcp(logistics_url: str, token: str, destination: str, code: str) -> None:
    args = {"origin_warehouse_code": "ORL-01", "destination_postal_code": destination,
            "total_weight_lb": "1.0", "package_count": 1}  # fmt: skip
    result = await call(logistics_url, token, "calculate_shipping_cost", args)
    assert result.is_error and f"{code}:" in text_of(result)


@pytest.mark.parametrize(
    ("args", "tool", "outcome", "error_code"),
    [
        ({"tracking_number": "PZ0000000001"}, "track_shipment", "success", None),
        ({"tracking_number": "PZ9999999999"}, "track_shipment", "tool_error", "SHIPMENT_NOT_FOUND"),
        ({"origin_warehouse_code": "ORL-01", "destination_postal_code": "00503", "total_weight_lb": "1.0",
          "package_count": 1}, "calculate_shipping_cost", "upstream_error", "CARRIER_UNAVAILABLE"),
    ],
)  # fmt: skip
async def test_audit_outcomes(
    logistics_url: str,
    make_token: TokenFactory,
    session_factory: async_sessionmaker[AsyncSession],
    args: dict[str, Any],
    tool: str,
    outcome: str,
    error_code: str | None,
) -> None:
    """R2b-09: caller errors vs upstream failures are classified differently in the audit trail."""
    import uuid

    from sqlalchemy import select

    from promoops.db.models import ToolInvocation

    subject = f"user-{uuid.uuid4().hex[:8]}"
    await call(
        logistics_url, make_token(audience=logistics_url, scope="logistics:read", subject=subject), tool, args
    )
    async with session_factory() as s:
        row = (await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))).scalar_one()
    assert (row.server_name, row.tool_name, row.outcome, row.error_code) == (
        "promoops-logistics", tool, outcome, error_code,
    )  # fmt: skip


async def test_ready_when_carrier_down_and_holidays_respected(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    jwks: dict[str, Any],
    make_token: TokenFactory,
    carrier_url: str,
) -> None:
    """R2b-09: readiness does not depend on the carrier; configured holidays shift delivery dates."""
    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(
        database_url, logistics_mcp_resource=resource,
        logistics_mcp_allowed_hosts=["127.0.0.1:*"], logistics_mcp_allowed_origins=["http://127.0.0.1:*"],
    )  # fmt: skip
    ship = CAL.next_business_day_on_or_after(business_today() + timedelta(days=7))
    holiday = CAL.add_business_days(ship, 1)  # the day a 1-day GROUND shipment would otherwise arrive
    calendar = BusinessCalendar.with_holidays([holiday])

    async def no_sleep(_: float) -> None:
        return None

    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    verifier = McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True))
    tok = make_token(audience=resource, scope="logistics:read")
    args = {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101", "service_level": "GROUND",
            "ship_date": ship.isoformat()}  # fmt: skip

    for base_url, check in ((f"http://127.0.0.1:{free_port()}", "down"), (carrier_url, "holiday")):
        carrier = CarrierClient(base_url=base_url, api_key=SecretStr(CARRIER_TEST_KEY), timeout_seconds=0.5,
                                retry=RetryPolicy(max_retries=0), sleep=no_sleep)  # fmt: skip
        app = create_logistics_mcp_app(
            settings, service=LogisticsService(session_factory, carrier, calendar=calendar),
            session_factory=session_factory, token_verifier=verifier,
        )  # fmt: skip
        async with serve_app(app, port) as base:
            if check == "down":
                async with httpx.AsyncClient() as http:
                    assert (await http.get(f"{base}/health/ready")).status_code == 200
                result = await call(resource, tok, "estimate_delivery_date", args)
                codes = ("CARRIER_UNAVAILABLE:", "CARRIER_TIMEOUT:")  # Windows refuses loopback slowly
                assert result.is_error and any(c in text_of(result) for c in codes)
            else:
                body = (await call(resource, tok, "estimate_delivery_date", args)).structured_content
                assert body["estimated_delivery_date"] == calendar.add_business_days(ship, 1).isoformat()
                assert body["estimated_delivery_date"] != holiday.isoformat()
        await carrier.aclose()
    await jwks_http.aclose()
