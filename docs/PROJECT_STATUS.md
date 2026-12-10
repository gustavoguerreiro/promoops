# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 1 (secure MCP vertical slice): complete, Locally verified, Independently reviewed (by AI reviewers).** Human review is pending, and Phase 2 has not started.

## Completed capabilities
- Phase 0 docs: research (job description, public HIT/PromoStandards information, technical standards), PRD, architecture with 9 Mermaid diagrams, MCP/API/data contracts, threat model, authorization model, test strategy, ADR-0001…0006, CLAUDE.md, traceability matrix.
- inventory-mcp (`check_stock_availability`):
  - MCP 2026-07-28 over Streamable HTTP, with legacy clients supported;
  - OAuth resource server with RFC 9728 metadata and JWT validation (RS256, `iss`/`aud`/`typ`/`exp`, pinned JWKS with rate-limited refresh);
  - per-tool scope check; Host/Origin protection; durable audit of tool executions.
- FastAPI `GET /api/v1/inventory/availability` sharing the same service, with problem+json errors and correlation IDs.
- PostgreSQL schema (Alembic `0001`) and deterministic, idempotent seed covering 10 scenarios.
- Docker image (non-root, read-only FS); Compose stack with Keycloak realm-as-code; `make bootstrap|up|seed|demo|test|test-e2e|lint|typecheck|down|clean`.

## Latest verified results (2026-12-10, Windows 11, Docker Desktop 29.8, Python 3.13.0 via uv)
| Check | Command | Result |
|---|---|---|
| Lint | `make lint` | All checks passed; 71+ files formatted |
| Types | `make typecheck` | mypy strict: no issues in 28 source files |
| Tests | `make test` | **129 passed**, 6 deselected (E2E), coverage 83% (domain 96%, service 97%, jwt 97%, MCP server 97%, API 95%; entrypoints and demo uncovered by design) |
| E2E | `make up && make seed && make test-e2e` | **6 passed** with real Keycloak 26.4 tokens |
| Demo | `make demo` | All 7 sections completed: 7 scenarios, 3 rejections, 401 without a token, 403 without the scope |
| Mutation checks | disable PyJWT `aud` verification; revert the audit fix | Expected tests failed in both cases; code restored |

## In progress
Nothing.

## Remaining tasks (next phases)
- Phase 2: simulated SOAP legacy ERP (+ legacy schema), orders-mcp, REST carrier simulator and logistics-mcp, GraphQL catalog and catalog-mcp, MinIO/S3.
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
1. Gustavo reviews the security-sensitive Phase 1 files (`security/jwt.py`, `security/mcp_auth.py`, `mcp_servers/inventory/server.py`, `inventory/domain.py`, the migration, the Keycloak realm) and reproduces the demo.
2. Confirm or amend the pending decisions.
3. Start Phase 2 with a feature spec `specs/features/legacy-erp-soap.md` before any code.
