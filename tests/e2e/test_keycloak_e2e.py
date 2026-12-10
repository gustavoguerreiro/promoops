"""End-to-end against the running compose stack (`make up && make seed`, then `make test-e2e`).

Proves what the contract suite cannot: tokens minted by a real Keycloak (realm-as-code) carry the right
issuer, audience and scopes, and the containerized MCP server accepts/rejects them accordingly.
"""

import os
import uuid

import asyncpg
import httpx
import jwt
import pytest

from promoops.clients.inventory_mcp import (
    ClientCredentials,
    fetch_client_credentials_token,
)

pytestmark = pytest.mark.e2e

MCP_URL = os.environ.get("DEMO_MCP_URL", "http://localhost:8101/mcp")
TOKEN_URL = os.environ.get(
    "DEMO_TOKEN_URL", "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
)
ISSUER = "http://localhost:8180/realms/promoops"


def _secret(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set: run via `make test-e2e` with the stack up")
    return value


def _agent(scope: str = "inventory:read") -> ClientCredentials:
    return ClientCredentials(TOKEN_URL, "promoops-demo-agent", _secret("DEMO_AGENT_CLIENT_SECRET"), scope)


async def test_keycloak_token_claims_match_resource_server_expectations() -> None:
    token = await fetch_client_credentials_token(_agent())
    claims = jwt.decode(token, options={"verify_signature": False})  # inspection only; the server verifies
    assert claims["iss"] == ISSUER
    aud = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    assert MCP_URL in aud
    assert "inventory:read" in claims["scope"].split()
    assert claims["azp"] == "promoops-demo-agent" and claims["sub"]


async def test_real_token_accepted_and_call_audited() -> None:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = await fetch_client_credentials_token(_agent())
    subject = jwt.decode(token, options={"verify_signature": False})["sub"]
    # A unique correlation ID pins the audit assertion to *this* call (review F-11).
    correlation_id = str(uuid.uuid4())
    headers = {"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id}
    async with (
        httpx2.AsyncClient(headers=headers) as http,
        Client(streamable_http_client(MCP_URL, http_client=http)) as client,
    ):
        assert client.session.protocol_version == "2026-07-28"  # type: ignore[attr-defined]
        result = await client.call_tool("check_stock_availability", {"sku": "WB-100-BLUE", "quantity": 2000})
    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["status"] == "FULFILLABLE_SINGLE_WAREHOUSE"

    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=5433,
        user="promoops",
        database="promoops",
        password=_secret("POSTGRES_PASSWORD"),
    )
    try:
        row = await conn.fetchrow(
            "SELECT subject, outcome FROM tool_invocations WHERE correlation_id = $1", correlation_id
        )
    finally:
        await conn.close()
    assert row is not None
    assert (row["subject"], row["outcome"]) == (subject, "success")


async def test_token_without_inventory_scope_has_no_mcp_audience() -> None:
    # Requesting no scope: the audience mapper lives on the inventory:read scope, so the token cannot
    # target inventory-mcp at all -> 401 (not even 403).
    token = await fetch_client_credentials_token(_agent(scope=""))
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        )
    assert resp.status_code == 401


async def test_audience_ok_but_scope_missing_is_403() -> None:
    creds = ClientCredentials(
        TOKEN_URL, "promoops-no-scope-client", _secret("DEMO_NOSCOPE_CLIENT_SECRET"), ""
    )
    token = await fetch_client_credentials_token(creds)
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        )
    assert resp.status_code == 403
    assert 'error="insufficient_scope"' in resp.headers["www-authenticate"]


async def test_tampered_real_token_rejected() -> None:
    token = await fetch_client_credentials_token(_agent())
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{signature[:-4]}{'AAAA' if not signature.endswith('AAAA') else 'BBBB'}"
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {tampered}", "Accept": "application/json, text/event-stream"},
        )
    assert resp.status_code == 401


async def test_service_health() -> None:
    async with httpx.AsyncClient() as http:
        for url in ("http://localhost:8101/health/ready", "http://localhost:8000/health/ready"):
            resp = await http.get(url, headers={"X-Correlation-ID": str(uuid.uuid4())})
            assert resp.status_code == 200, url
