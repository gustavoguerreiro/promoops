# Project Status

Last updated: 2026-12-11.

## Current phase
**Phase 5 complete:** Locally verified, Independently reviewed (`docs/reviews/phase-5-review.md`), inspected in a real browser.
- Phases 1–4 are complete and committed; each slice was independently reviewed.
- **Next: Phase 6:** containers for the dashboard, Helm/Kind, CI, Argo CD, Terraform (validated, never applied), observability.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers (14 tools in total):**
  - **inventory-mcp** (1 tool);
  - **orders-mcp** (3 tools, legacy SOAP ERP);
  - **logistics-mcp** (4 tools, carrier REST + business calendar);
  - **catalog-mcp** (6 tools: GraphQL catalog, Decimal pricing, product assets with verified short-lived links).
  - All four share the same plumbing: OAuth resource server, exclusive audience, per-tool scopes, audited tool runner.
- **Agent (Phase 3, `src/promoops/agent`, `src/promoops/quoting`):**
  - **Loop:** a manual tool-use loop over real MCP clients, one single-scope token per server (Keycloak client `promoops-agent`).
  - **Tool exposure:** an allowlist. The asset-link tool is hidden from the model.
  - **Providers:** Anthropic (`claude-opus-5-5`, adaptive thinking, refusal fallbacks, prompt caching), and a scripted provider that is simulated, with no LLM.
  - **Guards:** budgets on turns, tool calls, tokens, estimated cost and time; a grounding check.
  - **Quote:** the deterministic `quoting__prepare_fulfillment_quote` workflow (Decimal, shared business calendar, evidence digest) persists quotes.
  - **Record:** every run and step is stored (`agent_runs`, `agent_steps`) and linked to the servers' audit rows by correlation ID.
  - **CLI:** `make agent`.
- **Integrations:** SQL, SOAP, REST, GraphQL and S3. Each adapter has strict response validation, size caps, scoped retries and stable error codes.
- **Data:** migrations 0001–0005; deterministic seeds for the app DB, the ERP and object storage.
- **Background jobs and dashboard (Phase 5):**
  - Celery worker + beat on Redis: five locked, deadline-bounded jobs; alerts upserted by dedupe key and resolved only by complete scans; integration checks; scheduled reconciliation.
  - Redis read-through cache for ERP reads (honest `retrieved_at`, single-flight, fallback).
  - Dashboard API (human tokens, one scope per page, `audit:read`) and the React dashboard in `web/` (8 pages, PKCE login, role-based navigation enforced by the API).
- **Stack:** 15-service compose stack, hardened. Keycloak realm with four resource scopes and three clients. Demo steps 1–25.

## Latest verified results (2026-12-11, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (113 files); frontend `tsc -b` and `oxlint` clean; `npm run build` OK |
| `make test` | **686 passed**, 54 deselected (E2E + live), coverage 85% |
| `make clean && make up && make seed` | fresh install: 15 services healthy; 40 ERP factory orders; 9 customer assignments |
| `make test-e2e` | **53 passed** (users, exchange, drafting, approvals, ERP execution, reconciliation) |
| `make test-web` | **10 passed** (Playwright through the real Keycloak login: roles, real data, error state, approval flow, sign-in/out) |
| `make jobs` | five jobs SUCCEEDED; open alerts: 3 low stock, 1 stale, 7 delayed, 1 at risk, 2 shipment exceptions |
| `make demo` | complete, steps 1–25 |
| `pytest -m live_llm` | **not run**: paid; Gustavo declined for now (2026-12-11) |

## In progress
- Nothing. Phase 5 is committed as one change.

## Remaining tasks (next phases)
- Still open from earlier phases: `audit_events` for transport-level rejections, least-privilege DB roles.
- From the Phase 5 review: customer scoping of order reads (R5-03), a read-only ERP account for the API and worker (R5-04), history retention (R5-14).
- Phases 6–7: see `specs/PRD.md` §6 and README roadmap.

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
1. Phase 6: write its spec within the master prompt's scope (packaging, Kubernetes, CI/CD, IaC, observability), then implement.
2. Gustavo: try the dashboard (`make up && make seed && make web`, sign in as a demo user); approve (or not) one paid `live_llm` run; review the security-sensitive files of Phases 1–5.
