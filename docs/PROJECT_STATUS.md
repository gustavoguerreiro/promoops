# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 2 in progress.**
- 2a (SOAP ERP + orders-mcp) and 2b (REST carrier + logistics-mcp) are **complete, Locally verified and Independently reviewed**, and committed.
- Next is **2c** (GraphQL catalog + catalog-mcp). Its spec is written: `specs/features/2c-graphql-catalog.md`.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers:**
  - **inventory-mcp** (1 tool).
  - **orders-mcp** (3 tools, legacy SOAP ERP).
  - **logistics-mcp** (4 tools, carrier REST API + business calendar).
  - All three share the same plumbing: OAuth resource server, exclusive audience, per-tool scopes, audited tool runner.
- **Integration adapters with explicit resilience:**
  - scoped retries;
  - `Retry-After` honoured up to a cap;
  - uncompressed, size-capped reads;
  - Pydantic- and XSD-validated responses;
  - stable error codes, with upstream failures audited separately.
- **Simulators:** two runnable external-system test doubles (SOAP ERP with its own Postgres; REST carrier with rate limiting).
- **Data:** migrations 0001–0003; deterministic seeds.
- **Stack:** 9-service compose stack; Keycloak realm with three resource scopes; demo steps 1–18.

## Latest verified results (2026-12-10, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (56 files) |
| `make test` | **341 passed**, 13 deselected (E2E), coverage 85% |
| `make clean && make up && make seed` | fresh install: 9 services healthy |
| `make test-e2e` | **13 passed** (real Keycloak tokens) |
| `make demo` | complete (inventory, orders, logistics) |

## In progress
2c: implementation not started; the spec is ready.

## Remaining tasks (next phases)
- Phase 2: 2c GraphQL catalog + catalog-mcp; 2d MinIO/S3 artwork.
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
1. Implement 2c following its spec: Strawberry catalog simulator, fixed GraphQL documents in the adapter, Decimal pricing in our domain, catalog-mcp, tests, review.
2. Gustavo reviews the security-sensitive files of Phases 1–2b and confirms the pending decisions.
