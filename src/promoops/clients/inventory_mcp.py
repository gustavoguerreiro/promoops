"""Typed client for the inventory MCP server, built on the official SDK ``Client`` over Streamable HTTP.

The agent orchestrator (Phase 3) uses this instead of hand-rolled HTTP, so it speaks real MCP.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent, Tool

from promoops.inventory.schemas import StockAvailabilityResult

_ERROR_CODE = re.compile(r"\b([A-Z][A-Z_]{2,40}):\s")


class InventoryToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def parse_tool_error(result: CallToolResult) -> InventoryToolError:
    text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
    match = _ERROR_CODE.search(text)
    if match:
        code = match.group(1)
    elif "validation error" in text:
        # The SDK rejects schema-invalid arguments before our tool runs; its message has no code prefix.
        code = "INVALID_ARGUMENT"
    else:
        # Never guess "caller error" for an unrecognised failure (review F-10).
        code = "UNKNOWN_ERROR"
    return InventoryToolError(code, text)


@dataclass(frozen=True)
class ClientCredentials:
    token_url: str
    client_id: str
    client_secret: str
    scope: str


async def fetch_client_credentials_token(creds: ClientCredentials, *, http_timeout: float = 10.0) -> str:
    """OAuth 2.0 client_credentials grant. Used by machine identities (demo client, monitoring agent)."""
    async with httpx.AsyncClient(timeout=http_timeout, trust_env=False) as http:
        response = await http.post(
            creds.token_url,
            # An empty `scope` parameter is invalid at Keycloak (HTTP 400); omit it to get default scopes.
            data={"grant_type": "client_credentials", **({"scope": creds.scope} if creds.scope else {})},
            auth=(creds.client_id, creds.client_secret),
        )
        response.raise_for_status()
        token = response.json()["access_token"]
        if not isinstance(token, str):
            raise ValueError("token endpoint returned no access_token")
        return token


class InventoryMcpClient:
    def __init__(self, client: Client) -> None:
        self._client = client

    @property
    def protocol_version(self) -> str | None:
        return getattr(self._client.session, "protocol_version", None)

    async def list_tools(self) -> list[Tool]:
        return list((await self._client.list_tools()).tools)

    async def check_stock_availability(
        self,
        sku: str,
        quantity: int,
        *,
        warehouse_codes: list[str] | None = None,
        allow_split_shipment: bool = True,
    ) -> StockAvailabilityResult:
        arguments: dict[str, object] = {
            "sku": sku,
            "quantity": quantity,
            "allow_split_shipment": allow_split_shipment,
        }
        if warehouse_codes is not None:
            arguments["warehouse_codes"] = warehouse_codes
        result = await self._client.call_tool("check_stock_availability", arguments)
        if result.is_error:
            raise parse_tool_error(result)
        # Validate the server's structured output against our own copy of the contract.
        return StockAvailabilityResult.model_validate(result.structured_content)


@asynccontextmanager
async def connect_inventory_mcp(
    url: str, access_token: str, *, timeout_seconds: float = 30.0
) -> AsyncIterator[InventoryMcpClient]:
    async with (
        httpx2.AsyncClient(
            trust_env=False,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=httpx2.Timeout(timeout_seconds),
        ) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        yield InventoryMcpClient(client)
