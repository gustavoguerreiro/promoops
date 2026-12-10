# Acceptance Criteria

Each criterion maps to evidence: a test ID or a reproducible command. The status lives in `docs/requirements-traceability-matrix.md`.

## Phase 1 — Secure MCP vertical slice

| ID | Criterion | Evidence |
|---|---|---|
| AC1-01 | A real MCP client connects to the running inventory-mcp over Streamable HTTP and negotiates protocol 2026-07-28 | `test_client_negotiates_current_protocol` |
| AC1-02 | The client discovers exactly the declared tool set (`check_stock_availability`), with input and output schemas | `test_tool_discovery_exact_set_and_schemas` |
| AC1-03 | An authorized call returns seeded database data, including an allocation plan and freshness metadata | `test_valid_call_returns_seeded_data`, `test_split_shipment_scenario`, `test_stale_warehouse_flagged` |
| AC1-04 | Invalid arguments (bad SKU pattern, quantity out of range, SQL-ish strings) are rejected without touching the DB | `test_invalid_arguments_rejected` |
| AC1-05 | Missing/invalid/expired/wrong-audience/wrong-issuer tokens → 401; missing scope → 403 | `test_unauthenticated_*`, `test_missing_scope_forbidden` |
| AC1-06 | Unknown and discontinued SKUs give stable tool error codes | `test_unknown_sku_error_code`, `test_discontinued_sku_error_code` |
| AC1-07 | No arbitrary SQL or generic tool exists | `test_tool_discovery_exact_set_and_schemas` asserts the exact tool set; schema patterns are unit-tested |
| AC1-08 | Each invocation is recorded in `tool_invocations` with the token subject | `test_invocation_is_audited` |
| AC1-09 | The REST API returns the same result model for the same inputs | `test_api_availability_matches_service` |
| AC1-10 | The workflow is reproducible: `make bootstrap && make up && make seed && make demo` | Documented in README and verified in the engineering log |
| AC1-11 | A real Keycloak-issued token is accepted, and a token without the scope is rejected (403), against the containerized server | `tests/e2e/test_keycloak_e2e.py` |

## Later phases

These are defined in `specs/PRD.md` §6 and the prompt-level acceptance list. They will be refined into feature specs (`specs/features/*.md`) before each phase starts.
