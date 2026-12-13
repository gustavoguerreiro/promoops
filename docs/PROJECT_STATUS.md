# Project Status

Last updated: 2026-12-13.

## Current phase
**Phase 6 complete.**
- **6a, observability and containers:** Locally verified, Independently reviewed (`docs/reviews/phase-6a-review.md`), committed.
- **6b, Kubernetes and GitOps:** Locally verified on Kind, Independently reviewed (`docs/reviews/phase-6b-review.md`), committed.
- **6c, CI/CD, Terraform and scanning:** workflows validated (actionlint), Terraform validated (never planned or applied), all scans clean or with scoped exceptions; Independently reviewed (`docs/reviews/phase-6c-review.md`); committed. No workflow has run on GitHub yet (not pushed).
- **Next: Phase 7** (hardening, performance, demo and interview preparation); Gustavo asked to continue straight on.
- Phases 1–5 are complete and committed; each slice was independently reviewed.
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
- **Observability (Phase 6a):** Prometheus metrics with closed labels in every service, opt-in OpenTelemetry traces through a redacting exporter (one trace per agent run across the API and the MCP servers), Grafana dashboard, seven runbooks; dashboard container with a strict CSP.
- **Kubernetes (Phase 6b):** one Helm chart; local Kind cluster with a registry and images by digest; default-deny NetworkPolicies (tested, including from other namespaces), PSA `restricted`; Argo CD reconciling from a local Git mirror, with a change and rollback demonstrated; 14 smoke tests.
- **Stack:** 16 services by default plus 3 in the `observability` profile, hardened. Keycloak realm with four resource scopes and three clients. Demo steps 1–25.

## Latest verified results (2026-12-11, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (113 files); frontend `tsc -b` and `oxlint` clean; `npm run build` OK |
| `make test` | **713 passed** (E2E, k8s and live deselected) |
| `make k8s-validate` | 144 chart + 3 Argo CD resources valid (kubeconform, strict) |
| `make k8s-smoke` | **14 passed** on Kind, release managed by Argo CD (agent run, NetworkPolicies, PSA, HPA) |
| `make ci-lint` / `make tf-validate` | 3 workflows, 0 errors / Terraform valid (init -backend=false) |
| `make scan` | gitleaks: no leaks in history; pip-audit and npm audit: 0; Trivy config: clean outside 2 scoped exceptions; Trivy images: no fixable HIGH/CRITICAL in the 5 images |
| E2E on the rebuilt images (Debian 13, no pip) | `make test-e2e`: 56 passed, 15 skipped (observability profile not running); `make test-web`: 10 passed |
| `make clean && make obs-up && make seed` | fresh install: 19 services healthy; 40 ERP factory orders; 9 customer assignments |
| `make test-e2e` | **71 passed** (Phases 1–5, plus observability: targets, metric families, dashboard expressions, one distributed trace, trace privacy, Grafana auth; plus the dashboard container) |
| `make test-web` | **10 passed** against the dashboard container (Playwright through the real Keycloak login) |
| `make jobs` | five jobs SUCCEEDED; open alerts: 3 low stock, 1 stale, 7 delayed, 1 at risk, 2 shipment exceptions |
| `make demo` | complete, steps 1–25 |
| `pytest -m live_llm` | **not run**: paid; Gustavo declined for now (2026-12-11) |

## In progress
- Phase 7: hardening, performance, demo and interview preparation.

## Remaining tasks (next phases)
- Still open from earlier phases: `audit_events` for transport-level rejections, least-privilege DB roles.
- From the Phase 5 review: customer scoping of order reads (R5-03), a read-only ERP account for the API and worker (R5-04), history retention (R5-14).
- Phase 6b–6c and Phase 7: see the master prompt's roadmap (`specs/PRD.md` §6, README).

## Blockers
- None for Phase 2.
- Resolved 2026-12-12: Phase 6 tooling installed with winget at Gustavo's request: kind v0.33.0, Helm v4.3.3, Terraform v1.17.3 (`kubectl` 1.36 was already present). New shells pick them up from PATH.

## Unresolved defects and risks (from `docs/reviews/phase-1-review.md`)
- **M-1:** requests rejected at the transport or schema layer are not durably audited (Phase 4).
- **L-2:** services connect as the Postgres superuser (Phase 4).
- **I-4:** unauthenticated Swagger UI loads JS from a CDN (Phase 6).

## Decisions awaiting human review
ADR-0001 (single distribution), ADR-0004 (scope-bound audience instead of RFC 8707), stale-data allocation policy (avoid vs. only flag warehouses with stale data), audit fail-open for reads, repository license.

## Next recommended action
1. Phase 7: spec, then hardening and portfolio preparation.
2. Gustavo: decide whether to push to GitHub (the workflows then run for real) — nothing is pushed without approval.
2. Gustavo: `make obs-up` and open Grafana (http://localhost:3000) and Jaeger (http://localhost:16686); approve (or not) one paid `live_llm` run; review the security-sensitive files.
