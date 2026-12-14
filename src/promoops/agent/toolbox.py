"""MCP toolbox for the agent (spec 3, FR-3-3, FR-3-4): real MCP clients, one token per server, allowlist.

- Tools are discovered live over Streamable HTTP and exposed to the model as `<server>__<tool>`, only if
  they are on MODEL_ALLOWLIST. The allowlist minimises exposure; the servers still enforce authorization.
- Each server gets its own client-credentials token carrying exactly one read scope (exclusive audience).
- Every request carries `x-correlation-id: <run_id>` so the servers' audit rows link back to the run.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from promoops.agent.types import ToolOutcome, ToolSpec
from promoops.clients.inventory_mcp import parse_tool_error

logger = logging.getLogger(__name__)

SEPARATOR = "__"
MAX_RESULT_BYTES = 64 * 1024
MAX_DESCRIPTION_CHARS = 2000
MAX_MESSAGE_CHARS = 500

# Read-only tools the model may see (spec 3, FR-3-3). `catalog.get_product_asset_link` is excluded on
# purpose: a presigned URL is a bearer capability and must not enter model context or provider logs.
MODEL_ALLOWLIST: dict[str, frozenset[str]] = {
    "inventory": frozenset({"check_stock_availability"}),
    "orders": frozenset(
        {
            "get_order_status",
            "get_purchase_order",
            "list_delayed_orders",
            # Drafting (4b) and executing an already *approved* order (4c). Approval itself is never
            # model-reachable: it is a human API action.
            "create_purchase_order_draft",
            "submit_purchase_order_for_approval",
            "submit_approved_purchase_order",
            "get_purchase_order_execution",
        }
    ),
    "logistics": frozenset(
        {"calculate_shipping_cost", "estimate_delivery_date", "track_shipment", "list_shipment_exceptions"}
    ),
    "catalog": frozenset(
        {
            "search_products",
            "get_product_details",
            "get_decoration_options",
            "price_product",
            "list_product_assets",
        }
    ),
}
# Calls the deterministic quote workflow makes on its own (code-chosen, not model-chosen).
WORKFLOW_TOOLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("catalog", "price_product"),
        ("catalog", "get_product_details"),
        ("inventory", "check_stock_availability"),
        ("logistics", "calculate_shipping_cost"),
    }
)


@dataclass(frozen=True)
class McpServerSpec:
    name: str
    url: str
    scope: str
    # Extra scopes for the same server, granted only if the acting user's roles allow them (spec 4b):
    # delegated runs ask for the drafting scopes; machine identities never do.
    optional_scopes: tuple[str, ...] = ()


class TokenSource(Protocol):
    async def token_for(self, scope: str, optional: tuple[str, ...] = ()) -> str: ...


@dataclass
class ClientCredentialsTokenSource:
    """OAuth 2.0 client credentials, one cached token per scope, refreshed 30 s before expiry."""

    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    http_timeout: float = 10.0
    # A token must outlive the run it is used for: tokens are not refreshed mid-run (review R3-05).
    min_validity_seconds: float = 30.0
    _cache: dict[str, tuple[str, float]] = field(default_factory=dict, repr=False)

    async def token_for(self, scope: str, optional: tuple[str, ...] = ()) -> str:
        # Machine identities request their single base scope only.
        cached = self._cache.get(scope)
        if cached and cached[1] > time.monotonic() + self.min_validity_seconds:
            return cached[0]
        async with httpx.AsyncClient(timeout=self.http_timeout, trust_env=False) as http:
            response = await http.post(
                self.token_url,
                data={"grant_type": "client_credentials", "scope": scope},
                auth=(self.client_id, self.client_secret),
            )
        response.raise_for_status()
        body = response.json()
        token, expires_in = body.get("access_token"), body.get("expires_in", 60)
        if not isinstance(token, str) or not isinstance(expires_in, int):
            raise ValueError("token endpoint returned an unexpected body")
        if expires_in <= self.min_validity_seconds:
            raise ValueError("token lifetime is shorter than the run timeout; raise the IdP lifespan")
        self._cache[scope] = (token, time.monotonic() + expires_in)
        return token


TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"  # noqa: S105 - a URN
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 - a URN, not a secret


class ScopeNotGrantedError(Exception):
    """The identity server did not grant the requested scope: the acting user's roles do not allow it."""

    reason = "NOT_PERMITTED_FOR_USER"


class TokenLifetimeError(Exception):
    """The delegated token would expire before the run's deadline. Keycloak 26.4 issues exchanged tokens
    with a fresh lifespan (review R4a-01), so this guards against a realm lifespan change."""

    reason = "TOKEN_EXPIRES_TOO_SOON"


@dataclass
class ExchangeTokenSource:
    """RFC 8693 standard token exchange (spec 4a, FR-4a-5): one delegated token per scope, for the user who
    owns `subject_token`. Keycloak grants a scope only if the *user's* roles allow it, so the agent can
    never exceed the user. The subject token goes only to the token endpoint, never to a resource server.
    Exchanged tokens get a fresh lifespan bounded by the user's SSO session, not by the subject token.
    """

    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    subject_token: str = field(repr=False)
    http_timeout: float = 10.0
    min_validity_seconds: float = 30.0
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)  # tests only

    async def token_for(self, scope: str, optional: tuple[str, ...] = ()) -> str:
        async with httpx.AsyncClient(
            timeout=self.http_timeout, transport=self.transport, trust_env=False
        ) as http:
            response = await http.post(
                self.token_url,
                data={
                    "grant_type": TOKEN_EXCHANGE_GRANT,
                    "subject_token": self.subject_token,
                    "subject_token_type": ACCESS_TOKEN_TYPE,
                    "requested_token_type": ACCESS_TOKEN_TYPE,
                    "scope": " ".join((scope, *optional)),
                },
                auth=(self.client_id, self.client_secret),
            )
        response.raise_for_status()
        body = response.json()
        token, expires_in, granted = body.get("access_token"), body.get("expires_in"), body.get("scope", "")
        if not isinstance(token, str) or not isinstance(expires_in, int) or not isinstance(granted, str):
            raise ValueError("token endpoint returned an unexpected body")
        if scope not in granted.split():
            raise ScopeNotGrantedError(scope)
        if expires_in <= self.min_validity_seconds:
            raise TokenLifetimeError(scope)
        return token


@dataclass
class _Server:
    spec: McpServerSpec
    client: Client
    tools: dict[str, Any]  # name -> mcp Tool (model-visible subset)
    all_tools: frozenset[str]


def model_tool_name(server: str, tool: str) -> str:
    return f"{server}{SEPARATOR}{tool}"


def split_tool_name(name: str) -> tuple[str, str] | None:
    server, sep, tool = name.partition(SEPARATOR)
    return (server, tool) if sep and server and tool else None


class McpToolbox:
    def __init__(
        self, servers: dict[str, _Server], unavailable: dict[str, str], timeout_seconds: float
    ) -> None:
        self._servers = servers
        self._unavailable = unavailable
        self._timeout = timeout_seconds

    @classmethod
    @asynccontextmanager
    async def connect(
        cls,
        servers: Sequence[McpServerSpec],
        tokens: TokenSource,
        *,
        correlation_id: str,
        timeout_seconds: float = 30.0,
    ) -> AsyncIterator["McpToolbox"]:
        connected: dict[str, _Server] = {}
        unavailable: dict[str, str] = {}
        async with AsyncExitStack() as stack:
            for spec in servers:
                inner = AsyncExitStack()
                try:
                    token = await tokens.token_for(spec.scope, spec.optional_scopes)
                    http = await inner.enter_async_context(
                        httpx2.AsyncClient(
                            trust_env=False,
                            headers={"Authorization": f"Bearer {token}", "x-correlation-id": correlation_id},
                            timeout=httpx2.Timeout(timeout_seconds),
                        )
                    )
                    client = await inner.enter_async_context(
                        Client(streamable_http_client(spec.url, http_client=http))
                    )
                    listed = (await client.list_tools()).tools
                except Exception as exc:  # noqa: BLE001 - a down server must not abort the run (spec 3 §8)
                    await _close_quietly(inner)
                    # Only our own exceptions carry a reason code; anything else is reported by type name,
                    # never by free text, because it reaches the model and the DB (review R4a-04).
                    unavailable[spec.name] = (
                        exc.reason
                        if isinstance(exc, ScopeNotGrantedError | TokenLifetimeError)
                        else type(exc).__name__
                    )
                    logger.warning(
                        "mcp_server_unavailable", extra={"server": spec.name, "error": type(exc).__name__}
                    )
                    continue
                stack.push_async_callback(inner.aclose)
                allowed = MODEL_ALLOWLIST.get(spec.name, frozenset())
                connected[spec.name] = _Server(
                    spec=spec,
                    client=client,
                    tools={t.name: t for t in listed if t.name in allowed},
                    all_tools=frozenset(t.name for t in listed),
                )
            yield cls(connected, unavailable, timeout_seconds)

    @property
    def unavailable_servers(self) -> dict[str, str]:
        return dict(self._unavailable)

    def tool_specs(self) -> list[ToolSpec]:
        specs = [
            ToolSpec(
                name=model_tool_name(server_name, tool.name),
                description=(tool.description or "")[:MAX_DESCRIPTION_CHARS],
                input_schema=tool.input_schema,
            )
            for server_name, server in self._servers.items()
            for tool in server.tools.values()
        ]
        return sorted(specs, key=lambda s: s.name)

    def is_model_tool(self, name: str) -> bool:
        parts = split_tool_name(name)
        return bool(parts and parts[0] in self._servers and parts[1] in self._servers[parts[0]].tools)

    async def call_model_tool(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        parts = split_tool_name(name)
        if parts is None or not self.is_model_tool(name):
            return ToolOutcome(
                ok=False, error_code="UNKNOWN_TOOL", message=f"No tool named {name!r} is available."
            )
        return await self._call(*parts, arguments)

    async def invoke(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Workflow calls: code-chosen and limited to WORKFLOW_TOOLS."""
        if (server, tool) not in WORKFLOW_TOOLS:
            return ToolOutcome(
                ok=False, error_code="UNKNOWN_TOOL", message=f"{server}.{tool} is not a workflow tool."
            )
        if server not in self._servers or tool not in self._servers[server].all_tools:
            return ToolOutcome(
                ok=False, error_code="SERVER_UNAVAILABLE", message=f"{server}.{tool} is not reachable.",
                server=server, tool=tool,
            )  # fmt: skip
        return await self._call(server, tool, arguments)

    async def _call(self, server: str, tool: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        started = time.perf_counter()

        def done(**kwargs: Any) -> ToolOutcome:
            elapsed = int((time.perf_counter() - started) * 1000)
            return ToolOutcome(server=server, tool=tool, duration_ms=elapsed, **kwargs)

        if "__invalid__" in arguments:
            return done(ok=False, error_code="INVALID_ARGUMENT", message="Tool input must be a JSON object.")
        try:
            async with asyncio.timeout(self._timeout):
                result = await self._servers[server].client.call_tool(tool, dict(arguments))
        except TimeoutError:
            return done(
                ok=False, error_code="TOOL_TIMEOUT", message=f"{server}.{tool} did not answer in time."
            )
        except Exception as exc:  # noqa: BLE001 - transport failures become a tool error for the model
            logger.warning(
                "mcp_call_failed", extra={"server": server, "tool": tool, "error": type(exc).__name__}
            )
            return done(
                ok=False, error_code="TOOL_TRANSPORT_ERROR", message=f"{server}.{tool} failed to respond."
            )
        if result.is_error:
            error = parse_tool_error(result)
            return done(ok=False, error_code=error.code, message=error.message[:MAX_MESSAGE_CHARS])
        data = result.structured_content
        if not isinstance(data, dict):
            return done(
                ok=False, error_code="NO_STRUCTURED_CONTENT", message=f"{server}.{tool} returned no data."
            )
        if len(json.dumps(data, default=str)) > MAX_RESULT_BYTES:
            return done(
                ok=False, error_code="RESULT_TOO_LARGE", message=f"{server}.{tool} returned too much data."
            )
        return done(ok=True, data=data)


async def _close_quietly(stack: AsyncExitStack) -> None:
    with suppress(Exception):  # best-effort cleanup of a failed connection
        await stack.aclose()
