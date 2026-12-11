"""orders-mcp drafting tools (spec 4b) over real MCP with test JWTs: scopes, schemas, identity from the token,
audit rows (review R4b-07). The ERP is never called by these tools, so it is not started here."""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.orchestrator import AgentOrchestrator
from promoops.agent.providers.scripted import ScriptedProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.db.models import Quote, ToolInvocation
from promoops.identity_demo import demo_user_id
from promoops.logistics.calendar import BusinessCalendar
from promoops.mcp_servers.orders.server import create_orders_mcp_app
from promoops.purchasing.service import PurchasingService
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.agent_fakes import NOW, FakeToolbox
from tests.conftest import JwksServer, TokenFactory, free_port, make_settings, make_validator, serve_app

pytestmark = pytest.mark.docker

PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"
RITA = demo_user_id("rita.rep")
DRAFTING = "orders:read orders:draft orders:request_approval"


@pytest.fixture(scope="module")
async def orders_url(database_url: str, session_factory: async_sessionmaker[AsyncSession],
                     jwks: dict[str, Any]) -> AsyncIterator[str]:  # fmt: skip
    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(database_url, orders_mcp_resource=resource, orders_mcp_allowed_hosts=["127.0.0.1:*"],
                             orders_mcp_allowed_origins=["http://127.0.0.1:*"])  # fmt: skip
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    purchasing = PurchasingService(
        session_factory, calendar=BusinessCalendar(), clock=lambda: NOW + timedelta(hours=1)
    )
    app = create_orders_mcp_app(settings, service=object(),  # type: ignore[arg-type]  # read tools unused here
                                session_factory=session_factory, purchasing=purchasing,
                                token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http,
                                                                                  exclusive_audience=True)))  # fmt: skip
    async with serve_app(app, port):
        yield resource
    await jwks_http.aclose()


async def quote(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    orch = AgentOrchestrator(ScriptedProvider(), FakeToolbox().factory(), SqlQuoteStore(sessions),
                             recorder=SqlRunRecorder(sessions), clock=lambda: NOW)  # fmt: skip
    run = await orch.run(PRIMARY, requested_by=f"user:{RITA}")
    assert run.quotes[0].quote_id is not None
    return run.quotes[0].quote_id


async def call(url: str, token: str, tool: str, args: dict[str, Any], correlation_id: str) -> Any:
    headers = {"Authorization": f"Bearer {token}", "x-correlation-id": correlation_id}
    async with (
        httpx2.AsyncClient(headers=headers) as http,
        Client(streamable_http_client(url, http_client=http)) as c,
    ):
        return await c.call_tool(tool, args)


def text(result: Any) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


async def test_drafting_tools_scopes_identity_and_audit(
    orders_url: str, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    quote_id = await quote(session_factory)
    cid = str(uuid.uuid4())
    read_only = make_token(audience=orders_url, scope="orders:read", subject=RITA, azp="promoops-agent")
    refused = await call(orders_url, read_only, "create_purchase_order_draft",
                         {"quote_id": str(quote_id), "customer_number": "C1001"}, cid)  # fmt: skip
    assert refused.is_error and "FORBIDDEN" in text(refused)

    token = make_token(audience=orders_url, scope=DRAFTING, subject=RITA, azp="promoops-agent")
    bad = await call(orders_url, token, "create_purchase_order_draft",
                     {"quote_id": str(quote_id), "customer_number": "C1001; DROP"}, cid)  # fmt: skip
    assert bad.is_error  # schema pattern
    other_user = make_token(
        audience=orders_url, scope=DRAFTING, subject=demo_user_id("olivia.ops"), azp="promoops-agent"
    )
    hidden = await call(orders_url, other_user, "create_purchase_order_draft",
                        {"quote_id": str(quote_id), "customer_number": "C1001"}, cid)  # fmt: skip
    assert hidden.is_error and "QUOTE_NOT_FOUND" in text(hidden)  # identity comes from the token only

    draft = await call(orders_url, token, "create_purchase_order_draft",
                       {"quote_id": str(quote_id), "customer_number": "C1001"}, cid)  # fmt: skip
    assert not draft.is_error and draft.structured_content["status"] == "DRAFT"
    approval = await call(orders_url, token, "submit_purchase_order_for_approval",
                          {"draft_id": draft.structured_content["draft_id"]}, cid)  # fmt: skip
    assert not approval.is_error and approval.structured_content["status"] == "PENDING"

    async with session_factory() as session:
        rows = (
            (await session.execute(select(ToolInvocation).where(ToolInvocation.correlation_id == cid)))
            .scalars()
            .all()
        )
    audited = sorted((r.tool_name, r.outcome, r.error_code, r.subject) for r in rows)
    assert ("create_purchase_order_draft", "forbidden", "FORBIDDEN", RITA) in audited
    assert (
        "create_purchase_order_draft",
        "tool_error",
        "QUOTE_NOT_FOUND",
        demo_user_id("olivia.ops"),
    ) in audited
    assert ("submit_purchase_order_for_approval", "success", None, RITA) in audited


async def test_integrity_failure_is_audited_as_upstream_error(
    orders_url: str, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    quote_id = await quote(session_factory)
    async with session_factory.begin() as session:  # extend the row's expiry behind the document's back
        await session.execute(
            update(Quote).where(Quote.id == quote_id).values(expires_at=NOW + timedelta(days=30))
        )
    cid = str(uuid.uuid4())
    token = make_token(audience=orders_url, scope=DRAFTING, subject=RITA, azp="promoops-agent")
    result = await call(orders_url, token, "create_purchase_order_draft",
                        {"quote_id": str(quote_id), "customer_number": "C1001"}, cid)  # fmt: skip
    assert result.is_error and "QUOTE_INTEGRITY_ERROR" in text(result)
    async with session_factory() as session:
        row = (
            await session.execute(select(ToolInvocation).where(ToolInvocation.correlation_id == cid))
        ).scalar_one()
    assert (row.outcome, row.error_code) == ("upstream_error", "QUOTE_INTEGRITY_ERROR")
