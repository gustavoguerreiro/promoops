# Technical Standards and Version Decisions

Verified on 2026-12-10. Sources are official documentation and the installed packages: `uv.lock` pins exact versions, and the APIs were checked against the installed SDK source, not only against docs.

## Model Context Protocol

| Item | Finding | Source |
|---|---|---|
| Latest protocol revision | **2026-07-28**. Previous revisions: 2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05 | modelcontextprotocol.io/specification, changelog |
| Breaking changes in 2026-07-28 | Removed protocol sessions (`Mcp-Session-Id`), the initialize handshake, the GET stream and ping. Added `server/discover`. Every POST carries `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers | spec changelog |
| Streamable HTTP | Single endpoint, POST per message, response is JSON or a request-scoped SSE stream. Servers **MUST** validate `Origin` (respond 403 if invalid) | spec `basic/transports/streamable-http` |
| Authorization | Optional, but when used the MCP server is an OAuth 2.1 resource server and **MUST** publish RFC 9728 Protected Resource Metadata. It must validate that tokens were issued for it (audience), and must not accept or pass through other tokens. Missing or invalid token → 401 with `WWW-Authenticate` `resource_metadata`. Insufficient scope → 403 `insufficient_scope` | spec `basic/authorization` |
| Client registration | Client ID Metadata Documents preferred. DCR (RFC 7591) deprecated in 2026-07-28 | spec changelog |

### Python SDK (`mcp`)

- Pinned: **mcp 2.3.0** (PyPI, released 2026-10-02). The 1.x line still gets fixes (1.30.0) but uses the old `FastMCP` API.
- Verified in the installed source:
  - `from mcp.server.mcpserver import MCPServer`. `mcp.server.fastmcp` now raises `ModuleNotFoundError` with a migration hint.
  - `TokenVerifier` protocol: `async verify_token(token) -> AccessToken | None`. `AccessToken` fields: `token, client_id, scopes, expires_at, resource, subject, claims`.
  - `AuthSettings(issuer_url, resource_server_url, required_scopes, validate_token_resource)`. Leaving `validate_token_resource` unset emits a deprecation warning; 3.0 will default it to `True`.
  - `MCPServer.streamable_http_app(json_response=, stateless_http=, transport_security=, max_request_body_size=, ...)` returns a Starlette app serving `/mcp` and `/.well-known/oauth-protected-resource/mcp`.
  - `TransportSecuritySettings(enable_dns_rebinding_protection, allowed_hosts, allowed_origins)`. It is only auto-enabled when the host is loopback, so container deployments must configure it explicitly.
  - Client: `from mcp import Client`, `from mcp.client.streamable_http import streamable_http_client(url, http_client=httpx2.AsyncClient(...))`. The HTTP library is **httpx2**; headers and auth go on that client.
  - Tool errors: `mcp.server.mcpserver.exceptions.ToolError` produces `CallToolResult(is_error=True)`.
- **Spike result** (2026-12-10, throwaway script, not committed):
  - Default client mode negotiated protocol `2026-07-28`.
  - Missing token → 401 with `resource_metadata`. Token without the required scope → 403.
  - Pydantic return type → `outputSchema` plus `structuredContent`.
  - Invalid argument type → `isError` result carrying the Pydantic validation message.

## Runtime and libraries

| Component | Version pinned | Rationale |
|---|---|---|
| Python | 3.13 | Stable, supported by every dependency. 3.15 is installed on the dev machine but too new for parts of the ecosystem |
| FastAPI | 0.166.0 | |
| Starlette | 1.10.0 | Starlette 1.x removed some deprecated helpers, so routes are added via `router.routes` |
| SQLAlchemy | 2.1.10 (async) + asyncpg 0.32 | |
| Alembic | 1.20.1 | |
| Pydantic | 2.14 | |
| PyJWT[crypto] | 2.15.1 | RS256 verification against JWKS |
| pytest 9.2 / pytest-asyncio 1.5 / testcontainers 4.15 | | Real PostgreSQL in tests |
| Ruff 0.17 / mypy 2.4 | | |
| uv | 0.13.5 | Lockfile `uv.lock` |
| PostgreSQL | 17 (container) | |
| Keycloak | 26.x (container) | Local OIDC provider. Does **not** natively implement RFC 8707 resource indicators, so audience binding is configured with audience mappers on client scopes (see ADR-0004) |

## Not yet verified

These will be verified in the phase that introduces them: Anthropic API tool use (Phase 3), Zeep/SOAP (Phase 2), Strawberry (Phase 2), Celery (Phase 5), Helm, Argo CD and Terraform (Phase 6). Helm, Kind and Terraform are **not installed** on the development machine as of 2026-12-10.
