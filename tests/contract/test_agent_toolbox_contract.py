"""Agent toolbox contract tests: real MCP client -> real catalog-mcp (spec 3, FR-3-3/3-4/3-9)."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.agent.toolbox import McpServerSpec, McpToolbox
from promoops.db.models import ToolInvocation
from tests.conftest import TokenFactory, free_port
from tests.contract.test_catalog_mcp_contract import catalog_mcp  # noqa: F401 - module-scoped server fixture

pytestmark = pytest.mark.docker


class Tokens:
    def __init__(self, make_token: TokenFactory, audience: str) -> None:
        self.make_token, self.audience, self.scopes = make_token, audience, []

    async def token_for(self, scope: str, optional: tuple[str, ...] = ()) -> str:
        self.scopes.append(scope)
        return self.make_token(audience=self.audience, scope=scope)


def servers(catalog_url: str) -> list[McpServerSpec]:
    return [
        McpServerSpec("catalog", catalog_url, "catalog:read"),
        # Nothing listens here: the toolbox must report it and keep going (spec 3 §8).
        McpServerSpec("logistics", f"http://127.0.0.1:{free_port()}/mcp", "logistics:read"),
    ]


async def test_discovery_allowlist_and_unavailable_server(catalog_mcp: str, make_token: TokenFactory) -> None:  # noqa: F811
    tokens = Tokens(make_token, catalog_mcp)
    async with McpToolbox.connect(servers(catalog_mcp), tokens, correlation_id=str(uuid.uuid4())) as box:
        names = [s.name for s in box.tool_specs()]
        assert names == [
            "catalog__get_decoration_options",
            "catalog__get_product_details",
            "catalog__list_product_assets",
            "catalog__price_product",
            "catalog__search_products",
        ]  # get_product_asset_link is discovered but never exposed (bearer URL)
        assert all(s.description and s.input_schema.get("type") == "object" for s in box.tool_specs())
        assert set(box.unavailable_servers) == {"logistics"}
    assert tokens.scopes == ["catalog:read", "logistics:read"]  # one single-scope token per server


async def test_calls_errors_and_correlation(
    catalog_mcp: str,  # noqa: F811
    make_token: TokenFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id = str(uuid.uuid4())
    async with McpToolbox.connect(
        servers(catalog_mcp), Tokens(make_token, catalog_mcp), correlation_id=run_id
    ) as box:
        found = await box.call_model_tool(
            "catalog__search_products", {"text": "water bottle", "color": "Blue"}
        )
        assert found.ok and found.data and found.data["products"][0]["product_code"] == "WB-100"
        details = await box.call_model_tool("catalog__get_product_details", {"product_code": "WB-100"})
        assert (
            details.ok
            and details.data
            and details.data["shipping"] == {"units_per_carton": 24, "carton_weight_lb": "22.0"}
        )

        missing = await box.call_model_tool("catalog__get_product_details", {"product_code": "ZZ-999"})
        assert (missing.ok, missing.error_code) == (False, "PRODUCT_NOT_FOUND")
        invalid = await box.call_model_tool("catalog__get_product_details", {"product_code": "'; DROP"})
        assert (invalid.ok, invalid.error_code) == (False, "INVALID_ARGUMENT")
        not_json = await box.call_model_tool("catalog__get_product_details", {"__invalid__": "[1, 2]"})
        assert not_json.error_code == "INVALID_ARGUMENT"

        hidden = await box.call_model_tool("catalog__get_product_asset_link", {"asset_id": str(uuid.uuid4())})
        assert hidden.error_code == "UNKNOWN_TOOL"
        assert (await box.call_model_tool("catalog_search_products", {})).error_code == "UNKNOWN_TOOL"

        # Workflow calls are limited to the quote's fixed set and to connected servers.
        assert (
            await box.invoke("catalog", "get_product_asset_link", {"asset_id": "x"})
        ).error_code == "UNKNOWN_TOOL"
        assert (await box.invoke("catalog", "search_products", {})).error_code == "UNKNOWN_TOOL"
        shipping = await box.invoke("logistics", "calculate_shipping_cost", {})
        assert shipping.error_code == "SERVER_UNAVAILABLE"
        priced = await box.invoke("catalog", "price_product",
                                  {"sku": "WB-100-BLUE", "quantity": 2000, "decoration_method_code": "SP"})  # fmt: skip
        assert priced.ok and priced.data and priced.data["grand_total"] == "10250.00"

    async with session_factory() as session:
        rows = (
            (await session.execute(select(ToolInvocation).where(ToolInvocation.correlation_id == run_id)))
            .scalars()
            .all()
        )
    # Every call that reached the server is audited under the run's correlation ID; the hidden tool never ran.
    # Every call that reached our tool code is audited under the run's correlation ID. The hidden tool, the
    # locally rejected non-object input and the SDK's schema rejection ('; DROP) never reached it.
    assert sorted((r.tool_name, r.outcome, r.error_code) for r in rows) == [
        ("get_product_details", "success", None),
        ("get_product_details", "tool_error", "PRODUCT_NOT_FOUND"),
        ("price_product", "success", None),
        ("search_products", "success", None),
    ]
    assert "get_product_asset_link" not in {r.tool_name for r in rows}
