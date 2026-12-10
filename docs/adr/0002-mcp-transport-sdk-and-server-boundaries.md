# ADR-0002: MCP transport, SDK version and server boundaries

- Status: Accepted (2026-12-10).
- Context: MCP spec 2026-07-28 removed protocol sessions and the initialize handshake. SDK `mcp` 2.x renamed `FastMCP` to `MCPServer` and changed the client API. The servers are remote, multi-user services behind Kubernetes.

## Decision
1. **SDK `mcp==2.3.0`** using `MCPServer`. Do not build on 1.x: it is on the old API, and a forced migration would follow soon after.
2. **Streamable HTTP** at `/mcp` with `stateless_http=True` and `json_response=True`. The tools are request/response with no progress or elicitation, so per-request statelessness allows plain horizontal scaling without sticky sessions. stdio is used only for local Inspector experiments.
3. **Domain-aligned servers** with one audience each: inventory (stock plus production capacity until proven separate), orders (ERP-backed), logistics (carrier), catalog (GraphQL plus S3), CRM (later). A server boundary is a **security** boundary (audience, scopes, credentials to one downstream system) as well as an ownership boundary.

## Alternatives
- One "business" MCP server with every tool: simpler, but a single audience grants every capability and couples ERP credentials with read-only data.
- Stateful sessions: needed only for server-initiated requests, which these tools don't use.

## Consequences
- `json_response=True` disables SSE progress notifications for long calls. Revisit this if a tool needs progress.
- Clients on 2025-era protocol revisions are served through the SDK's legacy path and are covered by a compatibility test (see `docs/mcp/compatibility-policy.md`).
