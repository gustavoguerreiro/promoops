# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 2 in progress.**
- 2a (legacy ERP over SOAP + orders-mcp) is **complete, Locally verified and Independently reviewed**. It is committed.
- Next is **2b** (carrier REST simulator + logistics-mcp). Its spec is written: `specs/features/2b-carrier-rest-logistics.md`.
- Human review is pending for everything.

## Completed capabilities
- Phase 0 docs (see README documentation map).
- **inventory-mcp** (`check_stock_availability`).
- **orders-mcp** (`get_order_status`, `get_purchase_order`, `list_delayed_orders`), backed by a hand-written SOAP 1.1 ERP simulator with its own legacy database. It is reached through a hardened zeep adapter: response-size cap, scoped retries, stable error codes, no credential or payload leakage.
- Shared MCP plumbing (`mcp_servers/common.py`): OAuth resource server, exclusive audience, per-tool scopes, audited tool runner, health routes.
- FastAPI inventory endpoint; PostgreSQL migrations 0001–0002; deterministic seeds for both databases.
- Compose stack of 7 services; Keycloak realm with `inventory:read` and `orders:read`; `make bootstrap|up|seed|demo|test|test-e2e`.

## Latest verified results (2026-12-10, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (44 files) |
| `make test` | **239 passed**, 11 deselected (E2E), coverage 84% |
| `make up` | 7 services healthy |
| `make test-e2e` | **11 passed** (real Keycloak tokens) |
| `make demo` | complete: inventory (7 scenarios) and orders (status, PO, delayed, ERP failure modes, cross-audience rejection) |

## In progress
2b: implementation not started; the spec is ready.

## Remaining tasks (next phases)
- Phase 2: 2b REST carrier + logistics-mcp; 2c GraphQL catalog + catalog-mcp; 2d MinIO/S3 artwork.
- Phase 3: agent orchestration (Anthropic + scripted provider), budgets, usage and cost tracking, quote engine.
- Phase 4: browser SSO, token exchange, PO drafts, approvals, idempotent execution, reconciliation, `audit_events`, least-privilege DB roles.
- Phases 5–7: see `specs/PRD.md` §6 and README roadmap.

## Blockers
- None for Phase 2.
- Phase 6 needs `kind`, `helm` and `terraform`, which are not installed on the dev machine (`kubectl` 1.36 is present).

## Unresolved defects and risks (from `docs/reviews/phase-1-review.md`)
- **M-1:** requests rejected at the transport or schema layer are not durably audited (Phase 4).
- **L-2:** services connect as the Postgres superuser (Phase 4).
- **I-4:** unauthenticated Swagger UI loads JS from a CDN (Phase 6).

## Decisions awaiting human review
ADR-0001 (single distribution), ADR-0004 (scope-bound audience instead of RFC 8707), stale-data allocation policy (avoid vs. only flag warehouses with stale data), audit fail-open for reads, repository license.

## Next recommended action
1. Implement 2b following its spec: carrier simulator package, migration 0003 (`warehouses.postal_code`), business calendar, adapter, logistics-mcp, compose, Keycloak scope, tests, review.
2. Gustavo reviews the security-sensitive files of Phases 1–2a and confirms the pending decisions.
