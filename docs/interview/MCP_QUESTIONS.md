# MCP questions

**1. What is MCP, in one sentence, and why use it here?**
- A protocol for exposing tools, resources and prompts to AI clients over a standard transport.
- Here it gives any MCP client (this project's agent, Claude Desktop, MCP Inspector) the same narrow, authenticated tools, instead of a bespoke API per model vendor.

**2. Which SDK, protocol revision and transport?**
- **SDK:** the Python SDK `mcp==2.3.0` with `MCPServer`.
- **Protocol:** revision 2026-07-28. Clients on 2025-11-25 and 2025-06-18 are still served (`test_legacy_protocol_client_still_supported`).
- **Transport:** Streamable HTTP at `/mcp`, with `stateless_http=True` and `json_response=True`.
- **Why that transport:** the tools are request/response, so replicas need no sticky sessions (ADR-0002).
- **Where:** `docs/mcp/compatibility-policy.md`.

**3. How does an MCP client find out how to authenticate?**
- The server is an OAuth 2.1 resource server. A request without a token gets `401` with `WWW-Authenticate: Bearer … resource_metadata=…`.
- The metadata document (RFC 9728, `/.well-known/oauth-protected-resource/mcp`) names the authorization server.
- A token without the tool's scope gets `403 insufficient_scope` naming the scope.
- Shown in `make demo` steps 6–7.

**4. Why not one MCP server with all 18 tools?**
- A server boundary is a security boundary: its own audience, its own upstream credentials, its own NetworkPolicy.
- **Trade-off:** more processes and tokens (`ENGINEERING_TRADEOFFS.md`).

**5. How do you design a tool?**
- One business question per tool, named for the question (`check_stock_availability`, not `query_inventory`).
- **Inputs:** strict input schemas: patterns, bounds, enums, and no free-form query arguments.
- **Outputs:** typed output schemas with freshness fields (`data_as_of`, `stale_data`, `retrieved_at`), so the client knows how current an answer is.
- **Outcomes that need a human** are explicit: `REQUIRES_SPLIT_SHIPMENT`, `REQUIRES_SAFETY_STOCK`.
- **Errors** carry stable codes, never exception text.

**6. How do you keep tool contracts stable?**
- Tool names, schemas and error codes are public contracts. Additive changes only. A breaking change gets a new tool name and a deprecation window.
- Contract tests snapshot the exact tool set and schemas over the real transport (`tests/contract/`).

**7. Where does authorization happen: in the client's tool filtering or the server?**
- **The server**, always. The agent's allowlist (which tools the model sees) is usability and least exposure, not security.
- Each server checks the token, the audience and the per-tool scope. The service then checks ownership and state; for example, drafts only from your own quote, for an assigned customer.

**8. How are tool calls audited?**
- `AuditedToolRunner` in `src/promoops/mcp_servers/common.py` wraps each tool. It writes subject, client, tool, outcome, error code, duration, sanitized arguments and the correlation ID to `tool_invocations`.
- Requests refused before the tool (no token, the server-wide scope, schema violations) are only in the access log (M-1, open).
- Every tool runs under a deadline, and unexpected exceptions become an opaque `INTERNAL_ERROR` with a correlation ID.

**9. How do traces cross the MCP boundary?**
- The agent's span context travels in the MCP request `_meta`.
- One trace per agent run covers the API and all four servers in Jaeger (`make obs-up`; `tests/e2e/test_observability_e2e.py`).
- A redacting exporter strips URLs, identifiers and exception text.

**10. How would you upgrade the SDK or protocol revision?**
- Follow the procedure in `docs/mcp/compatibility-policy.md`:
  1. Read the changelog.
  2. Bump on a branch.
  3. Run the contract and legacy-protocol tests.
  4. Smoke-test with MCP Inspector.
  5. Update the docs.

**11. What is deliberately not used?**
- **Sampling and elicitation:** they need stateful sessions.
- **Streaming progress:** `json_response=True`.
- **RFC 8707 resource indicators:** Keycloak binds audiences through scopes instead (ADR-0004, documented as a known deviation).
- **A gateway:** ADR-0003; forwarding user tokens would be token passthrough.

**12. Can Claude Desktop or MCP Inspector use these servers?**
- MCP Inspector: yes, with a bearer token; documented in `docs/mcp/compatibility-policy.md` ("Inspecting the server").
- Claude Desktop: it should work as a standard Streamable HTTP client with a bearer token, but that connection has not been tested.
