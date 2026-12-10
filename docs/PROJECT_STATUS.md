# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 2 complete.**
- 2a (SOAP ERP + orders-mcp), 2b (REST carrier + logistics-mcp), 2c (GraphQL catalog + catalog-mcp) and 2d (object storage + asset links) are each **Locally verified and Independently reviewed**, and committed.
- **Next: Phase 3**, agent orchestration across the four MCP servers for the primary scenario.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers (14 tools in total):**
  - **inventory-mcp** (1 tool);
  - **orders-mcp** (3 tools, legacy SOAP ERP);
  - **logistics-mcp** (4 tools, carrier REST + business calendar);
  - **catalog-mcp** (6 tools: GraphQL catalog, Decimal pricing, product assets with verified short-lived links).
  - All four share the same plumbing: OAuth resource server, exclusive audience, per-tool scopes, audited tool runner.
- **Integrations:** SQL, SOAP, REST, GraphQL and S3. Each adapter has strict response validation, size caps, scoped retries and stable error codes, with upstream failures audited separately.
- **Simulated external systems:** SOAP ERP with its own Postgres; REST carrier; Strawberry GraphQL catalog. Object storage is SeaweedFS (ADR-0008).
- **Data:** migrations 0001–0004; deterministic seeds for the app DB, the ERP and object storage.
- **Stack:** 12-service compose stack, hardened (non-root, read-only, `cap_drop`, loopback-bound storage internals, isolated storage network); Keycloak realm with four resource scopes; demo steps 1–23.

## Latest verified results (2026-12-10, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (73 files) |
| `make test` | **461 passed**, 21 deselected (E2E), coverage 85% |
| `make clean && make up && make seed` | fresh install: 12 services healthy |
| `make test-e2e` | **21 passed** (real Keycloak tokens, real containers) |
| `make demo` | complete (inventory, orders, logistics, catalog, assets) |

## In progress
Nothing. Phase 3 has not started.

## Remaining tasks (next phases)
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
1. Phase 3: write `specs/features/3-agent-orchestration.md` before any code:
   - provider abstraction (Anthropic + deterministic scripted provider, ADR-0006);
   - MCP client orchestration with per-resource tokens;
   - budgets, usage and cost tracking;
   - the primary-scenario quotation that combines the inventory allocation, the price breakdown and per-origin freight.
2. Gustavo reviews the security-sensitive files of Phases 1–2 and confirms the pending decisions (including ADR-0008).
