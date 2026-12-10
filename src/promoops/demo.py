"""Phase 1 demo: a real MCP client gets a real Keycloak token and exercises the inventory MCP server.

Run with ``make demo`` after ``make up && make seed``. Configuration comes from environment variables
(defaults match docker-compose.yml). No LLM is involved: this demonstrates the MCP and security layers.
"""

import asyncio
import os
import sys

import httpx

from promoops.clients.inventory_mcp import (
    ClientCredentials,
    InventoryToolError,
    connect_inventory_mcp,
    fetch_client_credentials_token,
)

MCP_URL = os.environ.get("DEMO_MCP_URL", "http://localhost:8101/mcp")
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

    print("\nDemo complete. Each call above is recorded in the tool_invocations table.")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
