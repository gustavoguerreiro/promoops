# Security Test Plan

Each row names the boundary where the property is proven. Status is updated as tests land. "P1 ✅" means implemented **and** passing in the latest recorded run (see `docs/PROJECT_STATUS.md`).

| Test | Boundary | File | Status |
|---|---|---|---|
| Missing bearer token → 401 + `resource_metadata` | inventory-mcp HTTP | `tests/contract/test_inventory_mcp_contract.py` | P1 |
| Invalid signature / `alg:none` / HS256-confusion / unknown kid / non-access token `typ` | Token verifier | `tests/unit/test_jwt_verifier.py` | P1 |
| SDK audience layer holds with verifier audience check disabled | MCP HTTP | `test_sdk_audience_layer_holds_when_verifier_audience_check_is_disabled` | P1 |
| Audit write failure does not change tool result | Tool + recorder | `tests/unit/test_inventory_tool_authz.py` | P1 |
| Expired / not-yet-valid token | Token verifier | same | P1 |
| Wrong issuer / wrong audience | Verifier + MCP HTTP | unit + contract | P1 |
| Missing scope → 403 at transport | inventory-mcp HTTP | contract | P1 |
| Missing scope inside tool (defence in depth) | Tool function | `tests/unit/test_inventory_tool_authz.py` | P1 |
| Token for API audience rejected by MCP server | MCP HTTP | contract | P1 |
| SQL-injection strings in `sku` rejected by schema | MCP + API | contract + API tests | P1 |
| Tool list contains no generic tools | MCP discovery | contract | P1 |
| Invalid Origin / Host → 403/421 | MCP HTTP | contract | P1 |
| Internal error leaks no SQL or stack trace | MCP + API | contract + API tests | P1 |
| Secret redaction in logs | Logging filter | `tests/unit/test_schemas_and_logging.py` | P1 |
| Malicious product description passed through as data only | MCP output | contract | P1 (data path), P3 (agent) |
| Unauthorized customer access (BOLA) | API/MCP | — | P4 |
| Approval bypass, replay, payload tampering, concurrent execution | orders-mcp / API | — | P4 |
| XXE / billion laughs in SOAP | ERP adapter | — | P2 |
| Malicious S3 object identifiers | catalog-mcp | — | P2 |
| Prompt-injection "submit 50,000 units without approval" | Execution boundary | — | P4 |
