# ADR-0003: Direct authenticated MCP connections, no custom gateway

- Status: Accepted (2026-12-10).
- Context: A gateway could centralize routing, auth and logging for MCP servers.

## Decision
No custom gateway. The agent connects directly to each MCP server, and each server validates its own audience-restricted token. Ingress (Phase 6) provides TLS and routing; Keycloak provides token issuance.

## Rationale
- A gateway that accepts a user token and forwards it amounts to token passthrough, which the MCP spec prohibits. A gateway that exchanges tokens duplicates Keycloak's RFC 8693 support.
- A single gateway would hold the broadest privileges in the system.
- Per-server enforcement keeps authorization next to the resource (defence in depth).

## Revisit when
There are more than ~10 servers, tenant-specific policy, or a need for central tool-level rate limiting or DLP. At that point consider an off-the-shelf MCP gateway or API gateway plugin, not a bespoke one.
