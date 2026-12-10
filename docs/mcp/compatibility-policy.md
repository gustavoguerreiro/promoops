# MCP Compatibility Policy

## Supported versions (as of 2026-12-10)

| Item | Supported |
|---|---|
| Protocol revision (primary) | **2026-07-28** |
| Protocol revisions (legacy, via SDK) | 2025-11-25, 2025-06-18. The SDK serves the initialize handshake for these. Earlier revisions are not tested |
| Python SDK | `mcp==2.3.0`, pinned exactly in `uv.lock` |
| Transport | Streamable HTTP only, for remote use. HTTP+SSE (deprecated) is not exposed. stdio is for local tooling only |

## Contract stability rules

Tool names, input schemas, output schemas and error codes are **public contracts**:
- **Additive** changes are allowed within a server's major version: new optional input fields with defaults, new output fields, new error codes, new tools.
- **Breaking** changes require a new tool name (e.g. `check_stock_availability_v2`) and a deprecation window of at least one release, in which both tools exist. Breaking changes include renaming or removing fields, tightening input validation, changing meaning, or changing a required scope.
- Error codes are never reused with a different meaning.
- `tests/contract/test_inventory_mcp_contract.py::test_tool_discovery_exact_set_and_schemas` snapshots the published tool set and the required fields. A failing snapshot is a review prompt, not something to update casually.

## Upgrade procedure (SDK or protocol revision)

1. Read the spec changelog and the SDK release notes and migration guide. Record the findings in `docs/research/technical-standards.md`.
2. Bump the version on a branch: `uv add mcp==X.Y.Z`.
3. Run `make test`. The contract suite exercises the real transport.
4. Run the legacy-protocol test (`test_legacy_protocol_client_still_supported`) to confirm older clients still work, or document the support being dropped.
5. Manually smoke-test with MCP Inspector (`uv run mcp dev` for stdio, or connect Inspector to `http://localhost:8101/mcp` with a bearer token).
6. Update this file, the changelog and the RTM.

## Known deviations

- Audience binding uses Keycloak audience mappers instead of the RFC 8707 `resource` parameter (ADR-0004).
- `json_response=True`: no streaming progress.

## Inspecting the server

```bash
# get a token (see README) then:
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP, URL: http://localhost:8101/mcp, Header: Authorization: Bearer <token>
```

The `npx` package name follows the SDK documentation's reference to the Node-based Inspector. Check the exact UI fields against the Inspector version you run.
