# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 2 in progress.**
- 2a (SOAP ERP + orders-mcp), 2b (REST carrier + logistics-mcp) and 2c (GraphQL catalog + catalog-mcp) are **complete, Locally verified and Independently reviewed**, and committed.
- Next is **2d** (S3/MinIO product assets). Its spec is written: `specs/features/2d-object-storage-artwork.md`.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers (12 tools in total):**
  - **inventory-mcp** (1 tool);
  - **orders-mcp** (3 tools, legacy SOAP ERP);
  - **logistics-mcp** (4 tools, carrier REST + business calendar);
  - **catalog-mcp** (4 tools, GraphQL catalog + deterministic Decimal pricing).
  - All four share the same plumbing: OAuth resource server, exclusive audience, per-tool scopes, audited tool runner.
- **Adapters:** hardened and consistent across SOAP, REST and GraphQL:
  - strict response validation;
  - identity encoding with raw-byte size caps;
  - scoped retries; `Retry-After` cap;
  - fixed GraphQL documents;
  - stable error codes, with upstream failures audited separately.
- **Simulators:** three runnable external-system test doubles (SOAP ERP with Postgres, REST carrier with rate limiting, Strawberry GraphQL catalog with abuse limits).
- **Data:** migrations 0001–0003; deterministic seeds.
- **Stack:** 11-service compose stack; Keycloak realm with four resource scopes; demo steps 1–22.

## Latest verified results (2026-12-10, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (68 files) |
| `make test` | **424 passed**, 15 deselected (E2E), coverage 85% |
| `make up && make seed` | 11 services healthy |
| `make test-e2e` | **15 passed** (real Keycloak tokens) |
| `make demo` | complete (inventory, orders, logistics, catalog) |

## In progress
2d: implementation not started; the spec is ready.

## Remaining tasks (next phases)
- Phase 2: 2d MinIO/S3 product assets (presigned links).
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
1. Implement 2d following its spec: MinIO in compose, `product_assets` table (migration 0004), least-privilege S3 policy, presigned links via catalog-mcp, tests, review.
2. Then Phase 3: agent orchestration chaining the 4 MCP servers for the primary scenario.
3. Gustavo reviews the security-sensitive files of Phases 1–2c and confirms the pending decisions.
