# Project Status

Last updated: 2026-12-14 (Phase 7b).

## Current phase
**Phase 7 complete: 7a (hardening) and 7b (portfolio: README, demo and interview material).**
- **7b:** README rewritten (no AI-assistance section, by Gustavo's decision of 2026-12-14), real dashboard screenshots (`make screenshots`), demo script, scenarios and expected results, interview material. Reviewed by an independent reviewer (`docs/reviews/phase-7b-review.md`, 15 findings, all fixed).
- **7a:** failure injection, load test, database optimization, two independent whole-repository reviews (`docs/reviews/phase-7a-review.md`), and a clean install from a fresh clone. Locally verified, Independently reviewed, committed.
- **GitHub (2026-12-14):** pushed and public; release workflow disabled. `ci` (728 passed) and `e2e` (56 passed, 15 skipped; Playwright 10 passed) pass on `f689509`. The first `e2e` run failed on a Compose difference (beat healthcheck), since fixed.
- **Phase 6** (6a observability, 6b Kubernetes and GitOps, 6c CI/CD, Terraform and scanning): complete, reviewed and committed. Pushed 2026-12-14 (see above); Terraform is validated only.
- Phases 1–5 are complete and committed; each slice was independently reviewed.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers (18 tools in total):**
  - **inventory-mcp** (1 tool);
  - **orders-mcp** (7 tools over the legacy SOAP ERP: 3 reads, draft, submit for approval, submit approved, execution status);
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
- **Data:** migrations 0001–0009; deterministic seeds for the app DB, the ERP and object storage.
- **Background jobs and dashboard (Phase 5):**
  - Celery worker + beat on Redis: five locked, deadline-bounded jobs; alerts upserted by dedupe key and resolved only by complete scans; integration checks; scheduled reconciliation.
  - Redis read-through cache for ERP reads (honest `retrieved_at`, single-flight, fallback).
  - Dashboard API (human tokens, one scope per page, `audit:read`) and the React dashboard in `web/` (8 pages, PKCE login, role-based navigation enforced by the API).
- **Observability (Phase 6a):** Prometheus metrics with closed labels in every service, opt-in OpenTelemetry traces through a redacting exporter (one trace per agent run across the API and the MCP servers), Grafana dashboard, seven runbooks; dashboard container with a strict CSP.
- **Kubernetes (Phase 6b):** one Helm chart; local Kind cluster with a registry and images by digest; default-deny NetworkPolicies (tested, including from other namespaces), PSA `restricted`; Argo CD reconciling from a local Git mirror, with a change and rollback demonstrated; 14 smoke tests.
- **Hardening (Phase 7a):** `make test-failure` (ERP, carrier, Redis, Keycloak and Postgres outages, with recovery); `make perf` (NFR-07 met); indexes and batched queries justified by measured plans (`docs/performance/`); API body limit; release workflow closed to forks; base images by digest.
- **Stack:** 16 services by default plus 3 in the `observability` profile, hardened. Keycloak realm with four resource scopes and three clients. Demo steps 1–25.

## Latest verified results (2026-12-13, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| Phase 7a: **fresh `git clone` of `a537d5b`** into a new directory, main stack stopped | `make bootstrap` (new secrets) 10 s, `make up` 97 s, `make seed`, `make demo` complete, `make test` 728 passed, `make jobs`, `make test-e2e` 56 passed / 15 skipped, `make test-web` 10 passed: **no manual step** (AC7a-04) |
| Phase 7a: `make lint` / `make typecheck` | clean / clean (116 files) |
| Phase 7a: `make test` | **728 passed** (E2E, failure, k8s and live deselected) |
| Phase 7a: `make test-e2e` / `make test-web` | 56 passed, 15 skipped (observability profile not running) / 10 passed |
| Phase 7a: `make test-failure` | **5 passed** in each of the last three consecutive runs (one earlier run failed with its output not kept; see the 7a review) |
| Phase 7a: `make perf` | NFR-07 met: `check_stock_availability` p95 77–110 ms over three runs, 0 errors (`docs/performance/RESULTS.md`) |
| `make lint` / `make typecheck` | clean / clean (113 files); frontend `tsc -b` and `oxlint` clean; `npm run build` OK |
| `make test` (end of Phase 6) | 713 passed |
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
- None.

## Remaining tasks
- Open from reviews (documented, not fixed): least-privilege database roles (L-2, now raised by R7S-02 because approvals gate money); durable audit of transport-level rejections (M-1); customer scoping of order reads (R5-03); a read-only ERP account (R5-04); history retention (R5-14); a time-window rate limit (R7S-04).

## Blockers
- None for Phase 2.
- Resolved 2026-12-12: Phase 6 tooling installed with winget at Gustavo's request: kind v0.33.0, Helm v4.3.3, Terraform v1.17.3 (`kubectl` 1.36 was already present). New shells pick them up from PATH.

## Unresolved defects and risks
- **L-2 / R7S-02:** every service uses the database owner's credentials; a compromised pod could forge an approval (KNOWN_LIMITATIONS).
- **M-1:** requests rejected at the transport or schema layer are not durably audited.
- **I-4:** unauthenticated Swagger UI loads JS from a CDN (local only; not exposed by the staging ingress).

## Decisions awaiting human review
ADR-0001 (single distribution), ADR-0004 (scope-bound audience instead of RFC 8707), stale-data allocation policy (avoid vs. only flag warehouses with stale data), audit fail-open for reads, repository license.

## Next recommended action
1. Fix L-2 / R7S-02 (per-service database roles) before any real deployment.
2. Gustavo: review the README and the demo script; run the 5-minute demo once from `docs/demo/DEMO_SCRIPT.md`.
3. Gustavo: decide whether to push to GitHub (the workflows then run for real); approve (or not) one paid `live_llm` run.
