"""catalog-mcp contract tests: real MCP client -> catalog-mcp (uvicorn) -> real GraphQL simulator (AC2c-04)."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.catalog.assets import AssetService
from promoops.catalog.service import CatalogService
from promoops.db.models import ToolInvocation
from promoops.integrations.catalog import CatalogClient
from promoops.integrations.resilience import RetryPolicy
from promoops.mcp_servers.catalog.server import create_catalog_mcp_app
from promoops.security.mcp_auth import McpJwtTokenVerifier
from tests.conftest import (
    CATALOG_TEST_KEY,
    JwksServer,
    TokenFactory,
    free_port,
    make_settings,
    make_storage,
    make_validator,
    serve_app,
)

pytestmark = pytest.mark.docker


async def _app(database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any],
               graphql_url: str, port: int, storage_url: str) -> tuple[Any, CatalogClient, httpx.AsyncClient, str]:  # fmt: skip
    resource = f"http://127.0.0.1:{port}/mcp"
    settings = make_settings(database_url, catalog_mcp_resource=resource, catalog_mcp_allowed_hosts=["127.0.0.1:*"],
                             catalog_mcp_allowed_origins=["http://127.0.0.1:*"])  # fmt: skip

    async def no_sleep(_: float) -> None:
        return None

    client = CatalogClient(endpoint_url=graphql_url, api_key=SecretStr(CATALOG_TEST_KEY), timeout_seconds=0.5,
                           retry=RetryPolicy(max_retries=0), sleep=no_sleep)  # fmt: skip
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    assets = AssetService(session_factory, make_storage(storage_url))
    app = create_catalog_mcp_app(settings, service=CatalogService(client), assets=assets, session_factory=session_factory,
                                 token_verifier=McpJwtTokenVerifier(make_validator(resource, jwks_http, exclusive_audience=True)))  # fmt: skip
    return app, client, jwks_http, resource


@pytest.fixture(scope="module")
async def catalog_mcp(database_url: str, session_factory: async_sessionmaker[AsyncSession], jwks: dict[str, Any],
                      catalog_url: str, storage_endpoint: str) -> AsyncIterator[str]:  # fmt: skip
    port = free_port()
    app, client, jwks_http, resource = await _app(
        database_url, session_factory, jwks, catalog_url, port, storage_endpoint
    )
    async with serve_app(app, port):
        yield resource
    await client.aclose()
    await jwks_http.aclose()


@pytest.fixture
def token(make_token: TokenFactory, catalog_mcp: str) -> str:
    return make_token(audience=catalog_mcp, scope="catalog:read")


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


async def test_discovery_has_no_generic_graphql_tool(catalog_mcp: str, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(catalog_mcp, http_client=http)) as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert sorted(tools) == [
        "get_decoration_options",
        "get_product_asset_link",
        "get_product_details",
        "list_product_assets",
        "price_product",
        "search_products",
    ]
    # No tool accepts an object key, bucket, path or URL.
    for tool in tools.values():
        assert not {"key", "object_key", "bucket", "path", "url"} & set(
            tool.input_schema.get("properties", {})
        )
    for tool in tools.values():
        assert not {"query", "document", "graphql"} & set(tool.input_schema.get("properties", {}))


async def test_primary_scenario_search_then_price(catalog_mcp: str, token: str) -> None:
    found = (
        await call(catalog_mcp, token, "search_products", {"text": "water bottle", "color": "Blue"})
    ).structured_content
    assert [p["product_code"] for p in found["products"]] == ["WB-100"]
    assert [v["sku"] for v in found["products"][0]["matching_variants"]] == ["WB-100-BLUE"]
    priced = (await call(catalog_mcp, token, "price_product",
                         {"sku": "WB-100-BLUE", "quantity": 2000, "decoration_method_code": "SP"})).structured_content  # fmt: skip
    assert (priced["unit_price"], priced["product_subtotal"], priced["setup_total"], priced["run_charge_total"],
            priced["grand_total"], priced["decorated_unit_price"]) == ("4.85", "9700.00", "50.00", "500.00",
                                                                      "10250.00", "5.1250")  # fmt: skip
    assert priced["is_binding"] is False and priced["production_business_days"] == 5


async def test_details_and_decorations(catalog_mcp: str, token: str) -> None:
    details = (
        await call(catalog_mcp, token, "get_product_details", {"product_code": "TUM-500"})
    ).structured_content
    assert "SYSTEM:" in details["description"]  # injection text passed through as untrusted data
    deco = (
        await call(catalog_mcp, token, "get_decoration_options", {"product_code": "WB-100"})
    ).structured_content
    assert {d["code"] for d in deco["decorations"]} == {"SP", "LE", "FC"}


@pytest.mark.parametrize(
    ("tool", "args", "code"),
    [
        (
            "price_product",
            {"sku": "WB-100-BLUE", "quantity": 50, "decoration_method_code": "SP"},
            "QUANTITY_BELOW_MINIMUM",
        ),
        (
            "price_product",
            {"sku": "WB-100-BLUE", "quantity": 500, "decoration_method_code": "PD"},
            "DECORATION_NOT_AVAILABLE",
        ),
        (
            "price_product",
            {"sku": "WB-100-RED", "quantity": 500, "decoration_method_code": "SP"},
            "SKU_NOT_FOUND",
        ),
        (
            "price_product",
            {"sku": "WB-100-BLUE", "quantity": 500, "decoration_method_code": "LE", "imprint_colors": 2},
            "INVALID_ARGUMENT",
        ),
        ("get_product_details", {"product_code": "XX-999"}, "PRODUCT_NOT_FOUND"),
    ],
)
async def test_error_codes(catalog_mcp: str, token: str, tool: str, args: dict[str, Any], code: str) -> None:
    result = await call(catalog_mcp, token, tool, args)
    assert result.is_error and f"{code}:" in text_of(result), text_of(result)


@pytest.mark.parametrize("text", ["__fail500", 'bottle"){__schema', "x" * 65, "<script>"])
async def test_search_text_pattern_blocks_injection_and_magic_triggers(
    catalog_mcp: str, token: str, text: str
) -> None:
    result = await call(catalog_mcp, token, "search_products", {"text": text})
    assert result.is_error and "validation error" in text_of(result)


async def test_catalog_down_is_upstream_error_and_server_stays_ready(
    database_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    jwks: dict[str, Any],
    make_token: TokenFactory,
    storage_endpoint: str,
) -> None:
    port = free_port()
    app, client, jwks_http, resource = await _app(database_url, session_factory, jwks,
                                                 f"http://127.0.0.1:{free_port()}/graphql", port, storage_endpoint)  # fmt: skip
    subject = f"user-{uuid.uuid4().hex[:8]}"
    async with serve_app(app, port) as base:
        async with httpx.AsyncClient() as http:
            assert (await http.get(f"{base}/health/ready")).status_code == 200
        result = await call(resource, make_token(audience=resource, scope="catalog:read", subject=subject),
                            "get_product_details", {"product_code": "WB-100"})  # fmt: skip
    assert result.is_error and any(c in text_of(result) for c in ("CATALOG_UNAVAILABLE:", "CATALOG_TIMEOUT:"))
    async with session_factory() as s:
        row = (await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))).scalar_one()
    assert (row.server_name, row.outcome) == ("promoops-catalog", "upstream_error")
    await client.aclose()
    await jwks_http.aclose()


async def test_other_tokens_rejected(catalog_mcp: str, make_token: TokenFactory) -> None:
    async def raw(tok: str) -> int:
        async with httpx.AsyncClient() as http:
            resp = await http.post(catalog_mcp, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                   headers={"Authorization": f"Bearer {tok}", "Accept": "application/json, text/event-stream"})  # fmt: skip
            return resp.status_code

    assert await raw(make_token(audience="http://localhost:8103/mcp", scope="catalog:read")) == 401
    assert await raw(make_token(audience=catalog_mcp, scope="logistics:read")) == 403
    assert (
        await raw(make_token(audience=[catalog_mcp, "http://localhost:8101/mcp"], scope="catalog:read"))
        == 401
    )


async def test_locations_bounded_by_product_not_method(catalog_mcp: str, token: str) -> None:
    """Regression for R2c-01: screen print offers 3 locations in general, but a backpack has only FRONT."""
    result = await call(catalog_mcp, token, "price_product",
                        {"sku": "BAG-600-GRY", "quantity": 500, "decoration_method_code": "SP", "locations": 3})  # fmt: skip
    assert result.is_error and "INVALID_ARGUMENT:" in text_of(result)
    deco = (
        await call(catalog_mcp, token, "get_decoration_options", {"product_code": "BAG-600"})
    ).structured_content
    assert deco["decorations"][0]["locations"] == ["FRONT"]


async def test_search_by_colour_words_and_inactive_variants(catalog_mcp: str, token: str) -> None:
    found = (
        await call(catalog_mcp, token, "search_products", {"text": "blue water bottle"})
    ).structured_content
    assert [p["product_code"] for p in found["products"]] == ["WB-100"]
    red = (await call(catalog_mcp, token, "search_products", {"color": "Red"})).structured_content
    # WB-100's only red variant is inactive, so it must not be offered (R2c-08); BAG-600-RED is active.
    assert [p["product_code"] for p in red["products"]] == ["BAG-600"]


async def test_domain_errors_are_audited_as_tool_errors(
    catalog_mcp: str, make_token: TokenFactory, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    subject = f"user-{uuid.uuid4().hex[:8]}"
    await call(catalog_mcp, make_token(audience=catalog_mcp, scope="catalog:read", subject=subject), "price_product",
               {"sku": "WB-100-BLUE", "quantity": 50, "decoration_method_code": "SP"})  # fmt: skip
    async with session_factory() as s:
        row = (await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))).scalar_one()
    assert (row.outcome, row.error_code) == ("tool_error", "QUANTITY_BELOW_MINIMUM")


async def test_assets_list_and_verified_download_link(catalog_mcp: str, token: str) -> None:
    import hashlib

    listed = (
        await call(catalog_mcp, token, "list_product_assets", {"product_code": "WB-100"})
    ).structured_content
    assert len(listed["assets"]) == 3 and all("object_key" not in a for a in listed["assets"])
    spec = next(a for a in listed["assets"] if a["asset_type"] == "SPEC_SHEET")
    link = (
        await call(catalog_mcp, token, "get_product_asset_link", {"asset_id": spec["asset_id"]})
    ).structured_content
    async with httpx.AsyncClient() as http:
        downloaded = await http.get(link["url"])
    assert downloaded.status_code == 200 and hashlib.sha256(downloaded.content).hexdigest() == link["sha256"]


@pytest.mark.parametrize(
    ("asset_id", "expect"),
    [
        ("00000000-0000-4000-8000-000000000000", "ASSET_NOT_FOUND:"),
        ("../../etc/passwd", "validation error"),
        ("products/WB-100/spec_sheet/wb-100-spec-sheet.pdf", "validation error"),
        ("6F1E5D2A-9C0B-4D8E-8A51-3B7C0E2F4A19", "validation error"),  # upper case is not the canonical form
    ],
)
async def test_asset_ids_cannot_address_arbitrary_objects(
    catalog_mcp: str, token: str, asset_id: str, expect: str
) -> None:
    result = await call(catalog_mcp, token, "get_product_asset_link", {"asset_id": asset_id})
    assert result.is_error and expect in text_of(result)


@pytest.mark.parametrize(
    ("make_row", "expected"),
    [
        (lambda: None, ("tool_error", "ASSET_NOT_FOUND")),  # unknown id: the caller's problem
        (lambda: "missing-object", ("upstream_error", "ASSET_INTEGRITY_ERROR")),  # registered but not stored
    ],
)
async def test_asset_audit_outcomes(
    catalog_mcp: str,
    make_token: TokenFactory,
    session_factory: async_sessionmaker[AsyncSession],
    make_row,
    expected,
) -> None:  # type: ignore[no-untyped-def]
    """Regression for R2d-06: caller errors vs storage failures are classified differently in the audit trail."""
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from promoops.db.models import ProductAsset

    asset_id = uuid.uuid4()
    if make_row() is not None:
        async with session_factory() as s, s.begin():
            s.add(ProductAsset(id=asset_id, product_code="TEST-3", asset_type="SPEC_SHEET",
                               object_key="products/TEST-3/spec_sheet/missing.pdf", filename="missing.pdf",
                               content_type="application/pdf", size_bytes=1, sha256="0" * 64, etag_md5="0" * 32,
                               created_at=datetime.now(UTC)))  # fmt: skip
    subject = f"user-{uuid.uuid4().hex[:8]}"
    try:
        await call(catalog_mcp, make_token(audience=catalog_mcp, scope="catalog:read", subject=subject),
                   "get_product_asset_link", {"asset_id": str(asset_id)})  # fmt: skip
        async with session_factory() as s:
            row = (
                await s.execute(select(ToolInvocation).where(ToolInvocation.subject == subject))
            ).scalar_one()
        assert (row.outcome, row.error_code) == expected
        assert set(row.arguments) == {"asset_id"}  # the audit row never stores a URL
    finally:
        async with session_factory() as s, s.begin():
            await s.execute(delete(ProductAsset).where(ProductAsset.product_code == "TEST-3"))
