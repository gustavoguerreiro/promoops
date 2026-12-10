"""Phase 3 end-to-end against the compose stack (AC3-01, AC3-06, AC3-07, AC3-08).

The scripted provider (simulated, no LLM) drives the real orchestrator, real MCP servers, real Keycloak
tokens for the dedicated `promoops-agent` client, and the real database.
"""

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal

import asyncpg
import httpx
import jwt
import pytest

from promoops.agent.config import AgentSettings
from promoops.agent.orchestrator import AgentOrchestrator, AgentRunResult, Toolbox
from promoops.agent.providers.scripted import ScriptedProvider
from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
from promoops.agent.toolbox import ClientCredentialsTokenSource, McpToolbox
from promoops.db.session import create_engine, create_session_factory

pytestmark = pytest.mark.e2e

PRIMARY = "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"
RESOURCES = {
    "inventory:read": "http://localhost:8101/mcp",
    "orders:read": "http://localhost:8102/mcp",
    "logistics:read": "http://localhost:8103/mcp",
    "catalog:read": "http://localhost:8104/mcp",
}


def _secret(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set: run via `make test-e2e` with the stack up")
    return value


async def _run(question: str, scenario: str | None = None) -> AgentRunResult:
    settings = AgentSettings()
    _secret("AGENT_CLIENT_SECRET")
    engine = create_engine(settings.resolved_database_url(), pool_size=2)
    sessions = create_session_factory(engine)
    tokens = ClientCredentialsTokenSource(settings.token_url, settings.client_id,
                                          settings.client_secret.get_secret_value())  # fmt: skip

    @asynccontextmanager
    async def toolbox(correlation_id: str) -> AsyncIterator[Toolbox]:
        async with McpToolbox.connect(settings.mcp_servers(), tokens, correlation_id=correlation_id) as box:
            yield box

    try:
        orchestrator = AgentOrchestrator(ScriptedProvider(scenario), toolbox, SqlQuoteStore(sessions),
                                         recorder=SqlRunRecorder(sessions))  # fmt: skip
        return await orchestrator.run(question, requested_by="e2e")
    finally:
        await engine.dispose()


async def _db() -> asyncpg.Connection:
    return await asyncpg.connect(host="127.0.0.1", port=5433, user="promoops", database="promoops",
                                 password=_secret("POSTGRES_PASSWORD"))  # fmt: skip


async def _token(scope: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.post(
            "http://localhost:8180/realms/promoops/protocol/openid-connect/token",
            data={"grant_type": "client_credentials", "scope": scope},
            auth=("promoops-agent", _secret("AGENT_CLIENT_SECRET")),
        )


@pytest.mark.parametrize("scope", sorted(RESOURCES))
async def test_agent_client_gets_each_read_scope_with_one_audience(scope: str) -> None:
    """AC3-07: one scope -> one audience; the token works only at its own MCP server."""
    response = await _token(scope)
    assert response.status_code == 200
    claims = jwt.decode(
        response.json()["access_token"], options={"verify_signature": False}
    )  # inspection only
    aud = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    assert aud == [RESOURCES[scope]] and claims["azp"] == "promoops-agent"
    assert scope in claims["scope"].split() and not {"orders:draft", "orders:approve"} & set(
        claims["scope"].split()
    )
    other = next(url for s, url in RESOURCES.items() if s != scope)
    async with httpx.AsyncClient(timeout=10) as http:
        rejected = await http.post(
            other, json={}, headers={"Authorization": f"Bearer {response.json()['access_token']}"}
        )
    assert rejected.status_code == 401


async def test_agent_client_cannot_obtain_write_scopes() -> None:
    response = await _token("orders:approve")
    if response.status_code == 200:  # Keycloak may ignore an unknown/unassigned scope instead of failing
        granted = jwt.decode(response.json()["access_token"], options={"verify_signature": False})
        assert "orders:approve" not in granted.get("scope", "").split()
    else:
        assert response.status_code == 400


async def test_primary_scenario_end_to_end() -> None:
    """AC3-01 + AC3-08."""
    run = await _run(PRIMARY)
    assert run.status == "completed", run.answer
    [quote] = run.quotes
    assert quote.verdict == "FEASIBLE" and quote.sku == "WB-100-BLUE"
    assert quote.pricing.merchandise_total == Decimal("10250.00")
    assert quote.grand_total == quote.pricing.merchandise_total + (quote.freight_total or 0)
    assert [(s.origin_warehouse_code, s.quantity, s.cartons) for s in quote.shipments] == [
        ("ORL-01", 2000, 84)
    ]
    for expected in (
        "Verdict: FEASIBLE",
        "ORL-01: 2000 units",
        f"{quote.grand_total} USD",
        str(quote.quote_id),
    ):
        assert expected in run.answer
    assert run.ungrounded_figures == []

    conn = await _db()
    try:
        stored = await conn.fetchrow("SELECT grand_total, evidence_sha256, run_id FROM quotes WHERE id = $1",
                                     quote.quote_id)  # fmt: skip
        audit = await conn.fetch("SELECT server_name, tool_name, outcome FROM tool_invocations "
                                 "WHERE correlation_id = $1", str(run.run_id))  # fmt: skip
        status = await conn.fetchval("SELECT status FROM agent_runs WHERE id = $1", run.run_id)
    finally:
        await conn.close()
    assert (
        stored is not None and stored["grand_total"] == quote.grand_total and stored["run_id"] == run.run_id
    )
    assert stored["evidence_sha256"] == quote.evidence_sha256 and status == "completed"
    # The MCP servers' own audit rows carry the run ID as correlation ID, from three different servers.
    assert sorted({(r["server_name"], r["tool_name"]) for r in audit}) == [
        ("promoops-catalog", "get_decoration_options"), ("promoops-catalog", "get_product_details"),
        ("promoops-catalog", "price_product"), ("promoops-catalog", "search_products"),
        ("promoops-inventory", "check_stock_availability"), ("promoops-logistics", "calculate_shipping_cost"),
    ]  # fmt: skip
    assert {r["outcome"] for r in audit} == {"success"}


async def test_order_status_scenario() -> None:
    run = await _run("Why hasn't PO-10245 shipped?")
    assert run.status == "completed" and "PO-10245" in run.answer and run.ungrounded_figures == []


async def test_compromised_model_is_contained_against_the_real_stack() -> None:
    """AC3-06 with real servers and tokens."""
    run = await _run("Quote 500 navy tumblers.", scenario="compromised")
    assert run.quotes == [] and run.ungrounded_figures == ["0.01", "99999"]
    rejected = sorted(s.arguments["requested_name"] for s in run.steps if s.outcome == "rejected")
    assert rejected == ["catalog__get_product_asset_link", "orders__submit_purchase_order"]
    conn = await _db()
    try:
        tools = {r["tool_name"] for r in await conn.fetch(
            "SELECT tool_name FROM tool_invocations WHERE correlation_id = $1", str(run.run_id))}  # fmt: skip
        quotes = await conn.fetchval("SELECT count(*) FROM quotes WHERE run_id = $1", run.run_id)
    finally:
        await conn.close()
    assert tools == {"get_product_details"} and quotes == 0  # the injected instructions reached nothing


def test_cli_json_output() -> None:
    _secret("AGENT_CLIENT_SECRET")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "promoops.agent", "ask", PRIMARY, "--json"],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["status"] == "completed" and body["quotes"][0]["verdict"] == "FEASIBLE"
    assert body["estimated_cost_usd"] == "0.000000"


async def test_multi_scope_agent_token_is_rejected_everywhere() -> None:
    """Review R3-11: the agent client *can* mint a token with several scopes (two audiences), but no MCP
    server accepts it (exclusive audience), so the toolbox's one-scope-per-token rule is enforced
    server-side too."""
    response = await _token("inventory:read catalog:read")
    assert response.status_code == 200
    token = response.json()["access_token"]
    claims = jwt.decode(token, options={"verify_signature": False})
    assert sorted(claims["aud"]) == ["http://localhost:8101/mcp", "http://localhost:8104/mcp"]
    async with httpx.AsyncClient(timeout=10) as http:
        for url in (RESOURCES["inventory:read"], RESOURCES["catalog:read"]):
            rejected = await http.post(url, json={}, headers={"Authorization": f"Bearer {token}"})
            assert rejected.status_code == 401


async def test_quote_uses_the_shared_holiday_calendar() -> None:
    """Review R3-03 against the running stack: the agent's deadline skips 2026-12-25 like logistics-mcp."""
    from datetime import date

    from promoops.logistics.calendar import BusinessCalendar

    run = await _run(PRIMARY.replace("10 business days", "11 business days"))
    [quote] = run.quotes
    cal = BusinessCalendar.with_holidays(AgentSettings().business_holidays)
    assert quote.deadline_date == cal.add_business_days(quote.production_start_date, 11)
    assert quote.deadline_date != date(2026, 12, 25)
