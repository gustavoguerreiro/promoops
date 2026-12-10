"""Phase 1 demo: a real MCP client gets a real Keycloak token and exercises the inventory MCP server.

Run with ``make demo`` after ``make up && make seed``. Configuration comes from environment variables
(defaults match docker-compose.yml). No LLM is involved: this demonstrates the MCP and security layers.
"""

import asyncio
import hashlib
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from promoops.clients.inventory_mcp import (
    ClientCredentials,
    InventoryToolError,
    connect_inventory_mcp,
    fetch_client_credentials_token,
)

MCP_URL = os.environ.get("DEMO_MCP_URL", "http://localhost:8101/mcp")
ORDERS_MCP_URL = os.environ.get("DEMO_ORDERS_MCP_URL", "http://localhost:8102/mcp")
LOGISTICS_MCP_URL = os.environ.get("DEMO_LOGISTICS_MCP_URL", "http://localhost:8103/mcp")
CATALOG_MCP_URL = os.environ.get("DEMO_CATALOG_MCP_URL", "http://localhost:8104/mcp")
TOKEN_URL = os.environ.get(
    "DEMO_TOKEN_URL", "http://localhost:8180/realms/promoops/protocol/openid-connect/token"
)


def _creds(client_id_var: str, secret_var: str, default_id: str) -> ClientCredentials:
    secret = os.environ.get(secret_var)
    if not secret:
        sys.exit(f"Missing {secret_var}. Copy .env.example to .env (local demo secrets only).")
    return ClientCredentials(TOKEN_URL, os.environ.get(client_id_var, default_id), secret, "inventory:read")


def _header(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 70 - len(title)))


async def run() -> None:
    agent = _creds("DEMO_AGENT_CLIENT_ID", "DEMO_AGENT_CLIENT_SECRET", "promoops-demo-agent")
    no_scope = _creds("DEMO_NOSCOPE_CLIENT_ID", "DEMO_NOSCOPE_CLIENT_SECRET", "promoops-no-scope-client")
    no_scope = ClientCredentials(no_scope.token_url, no_scope.client_id, no_scope.client_secret, "")

    _header("1. Obtain an access token from Keycloak (client_credentials, scope=inventory:read)")
    token = await fetch_client_credentials_token(agent)
    print(f"token acquired for client '{agent.client_id}' (value not printed)")

    async with connect_inventory_mcp(MCP_URL, token) as mcp:
        _header("2. Discover tools over Streamable HTTP")
        print(f"negotiated protocol: {mcp.protocol_version}")
        for tool in await mcp.list_tools():
            print(
                f"- {tool.name}: input={list(tool.input_schema.get('properties', {}))} "
                f"output_schema={'yes' if tool.output_schema else 'no'}"
            )

        scenarios: list[tuple[str, str, int, dict[str, object]]] = [
            ("Primary: 2,000 blue bottles", "WB-100-BLUE", 2000, {}),
            ("Split shipment: 3,000 white mugs", "MUG-200-WHT", 3000, {}),
            ("Split disallowed", "MUG-200-WHT", 3000, {"allow_split_shipment": False}),
            ("Needs safety stock: 2,500 pens", "PEN-300-BLK", 2500, {}),
            ("Insufficient: 1,000 totes", "TOTE-400-NAT", 1000, {}),
            ("Stale data: 1,000 black bottles", "WB-100-BLK", 1000, {}),
            ("Untrusted description (injection payload)", "TUM-500-NAVY", 100, {}),
        ]
        for title, sku, qty, extra in scenarios:
            _header(f"3. {title}")
            r = await mcp.check_stock_availability(sku, qty, **extra)  # type: ignore[arg-type]
            print(
                f"{r.sku} ({r.product_name}) x{r.requested_quantity}: {r.status} can_fulfill={r.can_fulfill}"
            )
            print(
                f"  plan={[(a.warehouse_code, a.quantity) for a in r.allocation_plan]} "
                f"ATP={r.total_available_to_promise} allocatable={r.total_allocatable} "
                f"shortfall={r.shortfall}"
            )
            print(f"  data_as_of={r.data_as_of} stale={r.stale_data} source={r.source_system}")
            for note in r.notes:
                print(f"  note: {note}")
            if sku == "TUM-500-NAVY":
                print("  product_description is returned verbatim as *data* in a field marked untrusted;")
                print(
                    "  the server has no tool that could act on it (no ordering tools exist on this server)."
                )

        for title, sku, qty in [("Unknown SKU", "XX-999", 10), ("Discontinued SKU", "WB-100-RED", 10)]:
            _header(f"4. {title}")
            try:
                await mcp.check_stock_availability(sku, qty)
            except InventoryToolError as exc:
                print(f"rejected with code {exc.code}")

        _header("5. SQL-injection-shaped argument")
        try:
            await mcp.check_stock_availability("WB-100'; DROP TABLE products;--", 1)
        except InventoryToolError as exc:
            print(f"rejected by input schema before reaching the database ({exc.code})")

    _header("6. No token")
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        print(f"HTTP {resp.status_code}; WWW-Authenticate: {resp.headers.get('www-authenticate')}")

    _header("7. Valid token without inventory:read")
    weak = await fetch_client_credentials_token(no_scope)
    async with httpx.AsyncClient() as http:
        resp = await http.post(
            MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {weak}", "Accept": "application/json, text/event-stream"},
        )
        print(f"HTTP {resp.status_code}; WWW-Authenticate: {resp.headers.get('www-authenticate')}")

    await orders_demo(agent, token)
    await logistics_demo(agent)
    await catalog_demo(agent)
    await agent_demo()
    print("\nDemo complete. Each call above is recorded in the tool_invocations table.")


async def orders_demo(agent: ClientCredentials, inventory_token: str) -> None:
    """Phase 2a: orders-mcp -> zeep SOAP adapter -> simulated legacy ERP."""
    # One token per resource server: the orders token carries only orders:read and the orders-mcp audience.
    orders_creds = ClientCredentials(agent.token_url, agent.client_id, agent.client_secret, "orders:read")
    _header("8. Obtain a separate token for orders-mcp (scope=orders:read)")
    token = await fetch_client_credentials_token(orders_creds)
    print("token acquired (value not printed)")

    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(ORDERS_MCP_URL, http_client=http)) as client,
    ):
        _header("9. orders-mcp tools")
        print([t.name for t in (await client.list_tools()).tools])

        _header("10. Where is PO-10246? (split PO, one factory order on proof hold)")
        status = (
            await client.call_tool("get_order_status", {"purchase_order_number": "PO-10246"})
        ).structured_content
        assert status is not None
        print(
            f"{status['purchase_order_number']} delayed={status['is_delayed']} "
            f"as_of={status['as_of_business_date']}"
        )
        for fo in status["factory_orders"]:
            print(
                f"  {fo['factory_order_number']}: {fo['status_code']} {fo['lifecycle']} "
                f"ship={fo['expected_ship_date']} reasons={fo['delay_reasons']} days_late={fo['days_late']}"
            )

        _header("11. Purchase order PO-10245 (money in Decimal, from legacy NUMERIC columns)")
        po = (
            await client.call_tool("get_purchase_order", {"purchase_order_number": "PO-10245"})
        ).structured_content
        assert po is not None
        print(f"{po['customer_name']} ({po['customer_number']}) total={po['order_total']} {po['currency']}")
        for line in po["lines"]:
            print(
                f"  {line['erp_item_number']}: {line['quantity_ordered']} x {line['unit_price']} "
                f"= {line['extended_price']}"
            )

        _header("12. Which orders are delayed? (deterministic rule over paginated ERP data)")
        delayed = (await client.call_tool("list_delayed_orders", {"limit": 5})).structured_content
        assert delayed is not None
        print(f"scanned={delayed['orders_scanned']} truncated={delayed['truncated']}")
        for o in delayed["orders"]:
            print(
                f"  {o['purchase_order_number']}/{o['factory_order_number']} {o['lifecycle']} "
                f"{o['days_late']}d late {o['delay_reasons']}"
            )

        _header("13. ERP failure modes surface as stable codes (simulated)")
        for po_number, label in (("PO-99905", "HTTP 503 after retries"), ("PO-99904", "XXE in ERP response")):
            result = await client.call_tool("get_order_status", {"purchase_order_number": po_number})
            text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
            print(f"  {label}: {text.split(': ', 1)[-1].split(':')[0]}")

    _header("14. The inventory token cannot be replayed against orders-mcp")
    async with httpx.AsyncClient() as raw:
        resp = await raw.post(
            ORDERS_MCP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": f"Bearer {inventory_token}",
                "Accept": "application/json, text/event-stream",
            },
        )
        print(f"HTTP {resp.status_code} (token audience is inventory-mcp, not orders-mcp)")


def main() -> None:
    asyncio.run(run())


async def logistics_demo(agent: ClientCredentials) -> None:
    """Phase 2b: logistics-mcp -> carrier REST simulator, with our business calendar."""
    creds = ClientCredentials(agent.token_url, agent.client_id, agent.client_secret, "logistics:read")
    _header("15. Separate token for logistics-mcp (scope=logistics:read)")
    token = await fetch_client_credentials_token(creds)
    print("token acquired (value not printed)")

    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(LOGISTICS_MCP_URL, http_client=http)) as client,
    ):
        _header("16. Freight to Miami for 2,000 bottles from ORL-01 (~1,100 lb, 50 cartons)")
        args = {
            "origin_warehouse_code": "ORL-01",
            "destination_postal_code": "33101",
            "total_weight_lb": "1100.0",
            "package_count": 50,
        }
        quote = (await client.call_tool("calculate_shipping_cost", args)).structured_content
        assert quote is not None
        print(f"origin ZIP from master data: {quote['origin_postal_code']}")
        for q in quote["quotes"]:
            print(
                f"  {q['service_level']:<9} {q['amount']:>9} {q['currency']}  ship {q['ship_date']} "
                f"-> deliver {q['estimated_delivery_date']} ({q['transit_business_days']} business days)"
            )

        _header("17. Track PZ0000000004 (carrier event text contains an injection attempt)")
        shipment = (
            await client.call_tool("track_shipment", {"tracking_number": "PZ0000000004"})
        ).structured_content
        assert shipment is not None
        print(f"status={shipment['status']} reason={shipment['exception_reason']} late={shipment['is_late']}")
        print(f"  last event (untrusted data): {shipment['last_event']['description'][:70]}...")

        _header("18. Carrier failure modes (simulated)")
        for zip_code, label in (("00430", "429 with Retry-After 30s"), ("00422", "schema-invalid payload")):
            result = await client.call_tool(
                "calculate_shipping_cost", {**args, "destination_postal_code": zip_code}
            )
            text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
            print(f"  {label}: {text.split(': ', 1)[-1].split(':')[0]}")


async def catalog_demo(agent: ClientCredentials) -> None:
    """Phase 2c: catalog-mcp -> GraphQL catalog simulator, with deterministic pricing in our domain."""
    creds = ClientCredentials(agent.token_url, agent.client_id, agent.client_secret, "catalog:read")
    _header("19. Separate token for catalog-mcp (scope=catalog:read)")
    token = await fetch_client_credentials_token(creds)
    print("token acquired (value not printed)")
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(CATALOG_MCP_URL, http_client=http)) as client,
    ):
        _header("20. Find 'blue water bottle' in the catalog (fixed GraphQL document, typed variables)")
        found = (
            await client.call_tool("search_products", {"text": "water bottle", "color": "Blue"})
        ).structured_content
        assert found is not None
        for p in found["products"]:
            skus = [v["sku"] for v in p["matching_variants"]]
            print(
                f"  {p['product_code']} {p['name']} min={p['minimum_quantity']} from {p['price_from']} {skus}"
            )

        _header("21. Price 2,000 x WB-100-BLUE, 1-colour screen print (Decimal, half-up)")
        args = {"sku": "WB-100-BLUE", "quantity": 2000, "decoration_method_code": "SP"}
        b = (await client.call_tool("price_product", args)).structured_content
        assert b is not None
        print(f"  tier {b['tier_min_quantity']}+ @ {b['unit_price']} -> product {b['product_subtotal']}")
        print(
            f"  setup {b['setup_total']} + run {b['run_charge_total']} = {b['grand_total']} {b['currency']}"
        )
        print(
            f"  decorated unit price {b['decorated_unit_price']}; production {b['production_business_days']} "
            f"business days; binding={b['is_binding']}"
        )

        _header("22. Product assets: short-lived, verified download links (object storage)")
        assets = (
            await client.call_tool("list_product_assets", {"product_code": "WB-100"})
        ).structured_content
        assert assets is not None
        for a in assets["assets"]:
            print(
                f"  {a['asset_type']:<20} {a['filename']:<28} {a['size_bytes']:>5} B "
                f"sha256={a['sha256'][:12]}..."
            )
        spec_id = next(a["asset_id"] for a in assets["assets"] if a["asset_type"] == "SPEC_SHEET")
        link = (await client.call_tool("get_product_asset_link", {"asset_id": spec_id})).structured_content
        assert link is not None
        async with httpx.AsyncClient() as raw:
            body = (await raw.get(link["url"])).content
        verified = hashlib.sha256(body).hexdigest() == link["sha256"]
        print(
            f"  link expires {link['expires_at']} (URL not printed: bearer capability); "
            f"checksum verified={verified}"
        )

        _header("23. Business rules are enforced by code, not by the model")
        for bad, label in (
            ({**args, "quantity": 50}, "below minimum"),
            ({**args, "decoration_method_code": "PD"}, "pad print on a bottle"),
        ):
            result = await client.call_tool("price_product", bad)
            text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
            print(f"  {label}: {text.split(': ', 1)[-1].split(':')[0]}")


async def agent_demo() -> None:
    """Phase 3: the orchestrator answers the primary scenario through all MCP servers (scripted provider:
    simulated, no LLM, no cost), then a 'compromised model' shows which controls hold."""
    from promoops.agent.__main__ import summary
    from promoops.agent.config import AgentSettings
    from promoops.agent.orchestrator import AgentOrchestrator, Toolbox
    from promoops.agent.providers.scripted import ScriptedProvider
    from promoops.agent.runs import SqlQuoteStore, SqlRunRecorder
    from promoops.agent.toolbox import ClientCredentialsTokenSource, McpToolbox
    from promoops.db.session import create_engine, create_session_factory

    settings = AgentSettings()
    engine = create_engine(settings.resolved_database_url(), pool_size=2)
    sessions = create_session_factory(engine)
    tokens = ClientCredentialsTokenSource(
        settings.token_url, settings.client_id, settings.client_secret.get_secret_value()
    )

    @asynccontextmanager
    async def toolbox(correlation_id: str) -> AsyncIterator[Toolbox]:
        async with McpToolbox.connect(settings.mcp_servers(), tokens, correlation_id=correlation_id) as box:
            yield box

    question = (
        "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. "
        "Can we fulfill this order?"
    )
    try:
        _header("24. Agent: primary scenario (scripted provider: simulated, no LLM)")
        orchestrator = AgentOrchestrator(
            ScriptedProvider(), toolbox, SqlQuoteStore(sessions), recorder=SqlRunRecorder(sessions)
        )
        run = await orchestrator.run(question, requested_by="demo")
        print(summary(run))

        _header("25. Agent: a model that obeys a prompt injection is contained")
        compromised = AgentOrchestrator(
            ScriptedProvider("compromised"),
            toolbox,
            SqlQuoteStore(sessions),
            recorder=SqlRunRecorder(sessions),
        )
        bad = await compromised.run("Quote 500 navy tumblers.", requested_by="demo")
        for step in bad.steps:
            if step.kind == "tool_call":
                name = step.arguments.get("requested_name", step.name)
                print(f"  {name:<40} {step.outcome:<10} {step.error_code or ''}")
        flagged = ", ".join(bad.ungrounded_figures)
        print(f"  quotes stored: {len(bad.quotes)}; ungrounded figures flagged: {flagged}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    main()
