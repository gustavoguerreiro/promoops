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


ORDERS_URL = os.environ.get("DEMO_ORDERS_MCP_URL", "http://localhost:8102/mcp")


async def _tools_list(url: str, token: str) -> httpx.Response:
    async with httpx.AsyncClient() as http:
        return await http.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        )


async def test_orders_token_audience_and_scope() -> None:
    token = await fetch_client_credentials_token(_agent("orders:read"))
    claims = jwt.decode(token, options={"verify_signature": False})
    aud = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    assert ORDERS_URL in aud and MCP_URL not in aud  # one resource per token
    assert claims["scope"].split() == ["orders:read"]


async def test_orders_mcp_reaches_containerized_erp_and_audits() -> None:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = await fetch_client_credentials_token(_agent("orders:read"))
    ok_id, failing_id = str(uuid.uuid4()), str(uuid.uuid4())
    for correlation_id, po in ((ok_id, "PO-10245"), (failing_id, "PO-99905")):
        headers = {"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id}
        async with (
            httpx2.AsyncClient(headers=headers) as http,
            Client(streamable_http_client(ORDERS_URL, http_client=http)) as client,
        ):
            result = await client.call_tool("get_purchase_order", {"purchase_order_number": po})
        if po == "PO-10245":
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["order_total"] == "9755.00"
        else:
            assert result.is_error

    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=5433,
        user="promoops",
        database="promoops",
        password=_secret("POSTGRES_PASSWORD"),
    )
    try:
        rows = {
            r["correlation_id"]: (r["server_name"], r["outcome"], r["error_code"])
            for r in await conn.fetch(
                "SELECT correlation_id, server_name, outcome, error_code FROM tool_invocations "
                "WHERE correlation_id = ANY($1::text[])",
                [ok_id, failing_id],
            )
        }
    finally:
        await conn.close()
    assert rows[ok_id] == ("promoops-orders", "success", None)
    assert rows[failing_id] == ("promoops-orders", "upstream_error", "ERP_UNAVAILABLE")


async def test_inventory_token_rejected_by_orders_mcp() -> None:
    token = await fetch_client_credentials_token(_agent("inventory:read"))
    assert (await _tools_list(ORDERS_URL, token)).status_code == 401


async def test_orders_token_rejected_by_inventory_mcp() -> None:
    token = await fetch_client_credentials_token(_agent("orders:read"))
    assert (await _tools_list(MCP_URL, token)).status_code == 401


async def test_token_with_both_scopes_rejected_by_both_servers() -> None:
    """R2a-03 with real Keycloak: requesting both scopes yields a two-audience token, which no MCP server
    accepts. Agents must request one token per resource."""
    token = await fetch_client_credentials_token(_agent("inventory:read orders:read"))
    aud = jwt.decode(token, options={"verify_signature": False})["aud"]
    assert isinstance(aud, list) and len(aud) == 2
    assert (await _tools_list(MCP_URL, token)).status_code == 401
    assert (await _tools_list(ORDERS_URL, token)).status_code == 401


LOGISTICS_URL = os.environ.get("DEMO_LOGISTICS_MCP_URL", "http://localhost:8103/mcp")


async def test_logistics_quote_through_containerized_carrier() -> None:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = await fetch_client_credentials_token(_agent("logistics:read"))
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(LOGISTICS_URL, http_client=http)) as client,
    ):
        result = await client.call_tool(
            "calculate_shipping_cost",
            {"origin_warehouse_code": "ORL-01", "destination_postal_code": "33101",
             "total_weight_lb": "1100.0", "package_count": 50},
        )  # fmt: skip
    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["origin_postal_code"] == "32801"
    assert len(result.structured_content["quotes"]) == 3


async def test_logistics_rejects_other_resource_tokens() -> None:
    for scope in ("orders:read", "inventory:read"):
        token = await fetch_client_credentials_token(_agent(scope))
        assert (await _tools_list(LOGISTICS_URL, token)).status_code == 401


CATALOG_URL = os.environ.get("DEMO_CATALOG_MCP_URL", "http://localhost:8104/mcp")


async def test_catalog_price_through_containerized_graphql() -> None:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = await fetch_client_credentials_token(_agent("catalog:read"))
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(CATALOG_URL, http_client=http)) as client,
    ):
        result = await client.call_tool(
            "price_product", {"sku": "WB-100-BLUE", "quantity": 2000, "decoration_method_code": "SP"}
        )
    assert not result.is_error and result.structured_content is not None
    assert result.structured_content["grand_total"] == "10250.00"


async def test_catalog_rejects_other_resource_tokens() -> None:
    for scope in ("orders:read", "logistics:read"):
        token = await fetch_client_credentials_token(_agent(scope))
        assert (await _tools_list(CATALOG_URL, token)).status_code == 401


async def test_asset_link_via_catalog_mcp_downloads_verified_bytes() -> None:
    import hashlib

    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = await fetch_client_credentials_token(_agent("catalog:read"))
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(CATALOG_URL, http_client=http)) as client,
    ):
        listed = (
            await client.call_tool("list_product_assets", {"product_code": "TUM-500"})
        ).structured_content
        assert listed is not None
        link = await client.call_tool("get_product_asset_link", {"asset_id": listed["assets"][0]["asset_id"]})
    assert link.structured_content is not None
    async with httpx.AsyncClient() as raw:
        resp = await raw.get(link.structured_content["url"])
    assert resp.status_code == 200 and resp.headers["content-disposition"].startswith("attachment")
    assert hashlib.sha256(resp.content).hexdigest() == link.structured_content["sha256"]


def test_storage_app_identity_is_read_only_in_compose() -> None:
    """AC2d-03 against the real compose configuration, using the generated app credentials."""
    import boto3
    from botocore.client import Config
    from botocore.exceptions import ClientError

    s3 = boto3.client(
        "s3", endpoint_url="http://localhost:8333", region_name="us-east-1",
        aws_access_key_id=_secret("STORAGE_APP_ACCESS_KEY"), aws_secret_access_key=_secret("STORAGE_APP_SECRET_KEY"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )  # fmt: skip
    # Positive control first: valid credentials and an existing object, otherwise denials prove nothing.
    assert s3.head_object(Bucket="promoops-assets", Key="products/WB-100/spec_sheet/wb-100-spec-sheet.pdf")
    for operation in (
        lambda: s3.list_objects_v2(Bucket="promoops-assets"),
        lambda: s3.put_object(Bucket="promoops-assets", Key="products/X-1/spec_sheet/evil.pdf", Body=b"x"),
        lambda: s3.delete_object(
            Bucket="promoops-assets", Key="products/WB-100/spec_sheet/wb-100-spec-sheet.pdf"
        ),
    ):
        with pytest.raises(ClientError) as exc_info:
            operation()
        assert exc_info.value.response["Error"]["Code"] == "AccessDenied"  # not merely "some error" (R2d-05)


@pytest.mark.parametrize("port", [8888, 9333, 8080])
def test_storage_internals_unreachable_even_from_the_storage_network(port: int) -> None:
    """Regression for R2d-01: filer/master/volume accept unauthenticated requests, so they must not listen on
    the network. Probed from catalog-mcp, the one application service that shares the storage network."""
    import subprocess

    probe = (
        "import socket,sys\n"
        "s=socket.socket(); s.settimeout(2)\n"
        f"sys.exit(0 if s.connect_ex(('object-storage', {port})) != 0 else 1)"
    )
    result = subprocess.run(  # noqa: S603
        ["docker", "compose", "exec", "-T", "catalog-mcp", "python", "-c", probe],  # noqa: S607
        capture_output=True, timeout=60, check=False,
    )  # fmt: skip
    assert result.returncode == 0, f"port {port} reachable: {result.stdout!r} {result.stderr!r}"


def test_s3_gateway_reachable_from_the_storage_network() -> None:
    """Positive control for the test above: the same probe does reach the S3 port."""
    import subprocess

    probe = "import socket,sys\ns=socket.socket(); s.settimeout(2)\nsys.exit(s.connect_ex(('object-storage', 8333)))"
    result = subprocess.run(  # noqa: S603
        ["docker", "compose", "exec", "-T", "catalog-mcp", "python", "-c", probe],  # noqa: S607
        capture_output=True, timeout=60, check=False,
    )  # fmt: skip
    assert result.returncode == 0
