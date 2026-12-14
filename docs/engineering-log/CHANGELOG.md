# Engineering Changelog

## 2026-12-14: first workflow runs on GitHub
- **Pushed** to `github.com/gustavoguerreiro/promoops` (public, renamed from `hitops`). The release workflow is disabled on GitHub, so no image is published.
- **First run:** `ci` passed. `e2e` failed at `make up`: the runner's Docker Compose refuses `up --wait` when a service has its healthcheck disabled (beat). Docker Compose v5.6.0 locally accepted it.
- **Fix:** beat now has a real healthcheck (its schedule store must have been written in the last 3 minutes). Verified locally (`healthy`). GitHub re-run on `f689509`: `ci` passed (728 passed), `e2e` passed (56 passed, 15 skipped; Playwright 10 passed).

## 2026-12-14: Phase 7b (README, demo and interview material)
- **Spec:** `specs/features/7b-portfolio.md`.
- **README:** rewritten for engineers evaluating the project: disclaimer, problem, architecture, integrations, authentication, approval flow, security, testing, Kubernetes, CI/CD, observability, known limitations, reviews. No AI-assistance section (Gustavo's decision).
- **Screenshots:** `make screenshots` captures six real dashboard screens from the local stack with Playwright, under a separate config so `make test-web` never writes into `docs/` (`docs/screenshots/`). CI lints the script.
- **Demo:** `docs/demo/DEMO_SCRIPT.md` (5-minute, 15-minute, deep dive), `DEMO_SCENARIOS.md`, `EXPECTED_RESULTS.md` (from a real `make demo`).
- **Interview:** technical walkthrough, architecture, security and MCP questions, trade-offs and hands-on exercises in `docs/interview/`.
- **Application framing:** a "Why I built this" section in the README; hiring-process notes removed from `docs/research/job-description-analysis.md`.
- **Review:** one independent reviewer, 15 findings (5 medium, 10 low), all fixed (`docs/reviews/phase-7b-review.md`). The main ones: over-claims on token scopes, audit coverage and what an injection can do; a hands-on exercise that could not show its result.

## 2026-12-13: Phase 7a (hardening: failure injection, performance, database, two reviewers)
- **Spec:** `specs/features/7a-hardening.md`.
- **Implemented:**
  - `make test-failure`: stops and restarts real containers (ERP, carrier, Redis, Keycloak, Postgres) and asserts degraded behaviour and recovery.
  - `make perf`: closed-loop load test of four scenarios. NFR-07 (`check_stock_availability` p95 < 200 ms) measured and met on this laptop (`docs/performance/RESULTS.md`).
  - Database work on a scratch database with months of synthetic volume:
    - three audit indexes justified by `EXPLAIN (ANALYZE)` (migration 0009);
    - the overview's per-job and per-integration queries batched into one `LATERAL` query and one loose index scan.
    - Overview p95 went from 277 to 124 ms (`docs/performance/DATABASE.md`, D-32).
- **Review:** two independent reviewers (security; architecture and correctness), 17 findings (`docs/reviews/phase-7a-review.md`). Fixed:
  - the release workflow could be driven by a fork's pull request (high);
  - an API body limit applied before authentication;
  - base images pinned by digest;
  - service HTTP clients ignore proxy variables;
  - a stuck `NOT_SENT` execution can be retried under a new key;
  - cancelled and abandoned agent runs are closed;
  - "low stock only" is filtered before the row limit;
  - value-level tests for the new queries;
  - stronger failure assertions;
  - stale documentation.
- **Clean install (FR-7a-5):** a fresh `git clone` of `a537d5b` ran bootstrap, up, seed, demo, test (728), test-e2e (56 passed, 15 skipped) and test-web (10) with no manual step.
- **Documented, not fixed:** database owner credentials in every service (L-2, raised by R7S-02); no time-window rate limit; an injection can make the agent send an already approved order early (accepted).

## 2026-12-13: Phase 6c (CI/CD, Terraform for AWS, scanning); Phase 6 complete
- **Spec:** `specs/features/6c-ci-terraform.md`; AWS design `docs/infrastructure/aws.md`.
- **Implemented:**
  - GitHub Actions:
    - `ci.yml`: lint, types, tests, dashboard, Helm, Terraform, scans, images;
    - `e2e.yml`: the Compose stack, backend E2E and Playwright;
    - `release.yml`: after CI, GHCR images with provenance and SBOM, and one promotion PR pinning their digests.
  - Workflow hardening: actions pinned by SHA, least-privilege tokens.
  - Terraform: VPC (three tiers, endpoints, flow logs); private EKS with KMS, Pod Identity and network-policy enforcement; RDS, ElastiCache, S3, ECR, Secrets Manager; least-privilege IAM; a staging environment.
  - `make ci-lint / tf-validate / scan`: gitleaks, pip-audit, npm audit, Trivy config and images.
- **Found by the scans and fixed:**
  - fixable OS vulnerabilities, and pip's vendored packages in the runtime images: Debian 13 base, security updates at build, pip removed from the runtime, Alpine updates for the dashboard image;
  - two scoped, documented exceptions (`docs/security/scan-exceptions.md`).
- **Review:** 12 findings (`docs/reviews/phase-6c-review.md`), including a CI job that needed `.env` and a registry mismatch between release and staging. All fixed or documented.
- **Not done (needs approval):** no workflow has run on GitHub (not pushed), and no Terraform plan or apply.

## 2026-12-13: Phase 6b (Kubernetes with Helm and Kind; GitOps with Argo CD)
- **Spec:** `specs/features/6b-kubernetes-gitops.md`; chart guide `infrastructure/helm/promoops/README.md`.
- **Implemented:**
  - One Helm chart for the platform: 16 components, hardened pods, default-deny NetworkPolicies, probes, HPA/PDB where meaningful, a migration Job (hook mode for external databases), seeds, Ingress for staging.
  - Kind cluster (pinned node) with a local registry; every image by digest; metrics-server and Argo CD from checksum-verified manifests.
  - Secret built from `.env` in memory; PSA `restricted` enforced.
  - `wait_for_schema` init container.
  - Argo CD v3.6.6 with an AppProject and per-environment Applications, syncing from a local Git mirror.
  - `make k8s-validate / k8s-up / k8s-smoke / k8s-gitops / k8s-gitops-demo / k8s-down`.
- **Deployed and tested on Kind:** 16/16 Deployments available. 14 smoke tests pass: an agent run end to end, NetworkPolicy denials (including from another namespace), PSA and the HPA's metrics. NetworkPolicy enforcement was confirmed by a counter-proof. Argo CD reconciled a committed change (2 dashboard replicas) and its `git revert`.
- **Found while deploying:** the hook/init-container deadlock (D-29), sync waves without their dependencies (D-30), and a host suspend that broke the control plane's credentials (documented).
- **Review:** 18 findings (`docs/reviews/phase-6b-review.md`), including the open NodePort rule (D-31) and the worker OOM. All fixed or documented.
- **Verification:**
  - `make lint` / `make typecheck`: clean.
  - `make test`: 710 passed.
  - `make k8s-validate`: 144 chart and 3 Argo CD resources valid.
  - `make k8s-smoke`: 14 passed against the Argo CD-managed deployment.

## 2026-12-12: Phase 6a (observability and the complete container deployment)
- **Spec:** `specs/features/6a-observability-and-containers.md`.
- **Implemented:**
  - Prometheus metrics on an internal port in every Python service: HTTP, MCP tools, upstream integrations, auth failures, cache, jobs, pending approvals, agent runs, LLM tokens and cost. Labels are closed sets; the worker uses multiprocess mode.
  - Opt-in OpenTelemetry traces through a redacting exporter: FastAPI spans by route template, MCP SDK spans, httpx, SQLAlchemy, Celery, and agent run, model turn and tool spans. One agent run is one trace across the API and the four MCP servers. Trace IDs appear in the JSON logs.
  - Compose profile `observability` (Prometheus, Jaeger, Grafana with a provisioned 22-panel dashboard); `make obs-up`.
  - Dashboard container: Node build → unprivileged nginx, strict CSP and security headers, read-only, served by `make up` on :5180.
  - Seven runbooks in `docs/runbooks/`.
- **Inspected:** the container dashboard showed no CSP violations; Grafana was checked in the browser. Found and fixed fractional "count" panels.
- **Review:** 12 findings (`docs/reviews/phase-6a-review.md`), including the `job` label collision (D-28) and identifiers in exported spans. All 12 were fixed or aligned.
- **Verification:**
  - `make lint` / `make typecheck`: clean.
  - `make test`: 696 passed.
  - Fresh install (`make clean && make obs-up && make seed`): 19 services healthy.
  - `make test-e2e`: 71 passed (including observability and container).
  - `make test-web`: 10 passed, against the container.
  - `make demo`: complete.

## 2026-12-11: Phase 5 (background jobs, operational alerts, Redis cache, operations dashboard)
- **Spec:** `specs/features/5-background-and-dashboard.md` (with a jobs runbook, §9).
- **Implemented:**
  - Celery worker + beat on Redis; five jobs (`monitor_inventory`, `monitor_orders`, `monitor_shipments`, `check_integrations`, `reconcile_executions`) with per-job locks, deadlines below the lock TTL, retries for upstream errors only, and a `job_executions` record per run;
  - migration 0008 (`operational_alerts` upserted by dedupe key, `job_executions`, `integration_checks`); deterministic alert rules, including orders at risk of missing the in-hands date;
  - Redis read-through cache for ERP reads that keeps the upstream `retrieved_at`, with single-flight and fallback to direct reads;
  - dashboard read API (human tokens, one scope per page, new `audit:read` scope) and approvals with execution status;
  - React dashboard (`web/`): overview, assistant, inventory, orders, approvals, audit, integrations, LLM usage; Keycloak PKCE login; role-based navigation enforced by the API;
  - Playwright E2E (`make test-web`); `make jobs`, `make web`.
- **Inspected in a real browser** at 1440×900: found and fixed D-24 (port clash), D-25 (blank assistant page), D-26 (probe latency), D-27 (post-login route).
- **Review:** 15 findings (`docs/reviews/phase-5-review.md`). Fixed: 13 (R5-04 and R5-14 in part). Documented as open: customer scoping of order reads (R5-03), the shared ERP account and unaudited dashboard reads (R5-04), history retention (R5-14).
- **Verification:**
  - `make lint` / `make typecheck`: clean.
  - `make test`: 686 passed, coverage 85%.
  - Fresh install (`make clean && make up && make seed`): 15 services healthy.
  - `make test-e2e`: 53 passed.
  - `make test-web`: 10 passed.
  - `make demo`: complete.

## 2026-12-11: Phase 4c (idempotent ERP execution and reconciliation); Phase 4 complete
- **Spec:** `specs/features/4c-execution-reconciliation.md`. ADR-0005 implemented end to end.
- **Implemented:**
  - WSDL and simulator `SubmitPurchaseOrder` (idempotent by client reference; credit-hold and commit-then-hang fixtures) and `FindOrderByClientReference`;
  - adapter with single-send semantics;
  - migration 0007 (`po_executions`);
  - claim-before-send execution service with outcome mapping, and a guarded reconciler;
  - orders-mcp `submit_approved_purchase_order` / `get_purchase_order_execution`;
  - `make reconcile`; a scripted execution scenario.
- **Found against the simulator:** the ERP's 4-decimal unit prices lose cents on multi-unit charges, so charges are sent as one unit.
- **Review:** 11 findings (`docs/reviews/phase-4c-review.md`), including the reconciler ABA race (D-23).
- **Verification:**
  - `make test`: 611 passed.
  - Fresh install.
  - `make test-e2e`: 53 passed.
  - `make demo`: complete.

## 2026-12-11: Phase 4b (PO drafts and human approval bound to a payload digest)
- **Spec:** `specs/features/4b-drafts-approvals.md`. ADR-0005 implemented on the approval side.
- **Implemented:**
  - migration 0006 (`customer_assignments`, `purchase_order_drafts`, `approval_requests` with self-approval and decision-consistency CHECKs);
  - quote recomputation by replaying stored evidence;
  - orders-mcp `create_purchase_order_draft` / `submit_purchase_order_for_approval` (owner and assigned customer only; identifiers in, code-built content out);
  - API approvals (`orders:approve`, human only, digest echo, atomic one-winner transitions, integrity re-check before deciding);
  - role-gated drafting and approval scopes; fixed demo user IDs; a second ops manager;
  - a scripted drafting scenario.
- **Review:** 11 findings (`docs/reviews/phase-4b-review.md`), including the trusted-row-column defect (D-22).
- **Verification:**
  - `make test`: 591 passed.
  - `make test-e2e`: 50 passed.
  - `make demo`: complete.

## 2026-12-11: Phase 4a (identities, role-gated scopes, user-delegated agent runs)
- **Spec:** `specs/features/4a-identity-delegation.md`. ADR-0004 §6 implemented.
- **Realm:** roles; synthetic users with a generated password; role-gated client scopes; `agent:run`; browser PKCE client; test-only password-grant client; token exchange on `promoops-agent`; brute-force protection.
- **Code:**
  - `ExchangeTokenSource` (RFC 8693). Scopes the user may not have are reported as `NOT_PERMITTED_FOR_USER`.
  - API `POST/GET /api/v1/agent/runs`: human token, owner-only reads, global and per-user limits.
- **Fixed:** `.env.example` duplication and `init_env` key dedupe; a realm description over Keycloak's 255-character limit.
- **Review:** 10 findings (`docs/reviews/phase-4a-review.md`), including the corrected token-lifetime premise (D-21).
- **Verification:**
  - `make test`: 565 passed.
  - `make test-e2e`: 45 passed.
  - `make demo`: complete.

## 2026-12-10: Phase 3 (agent orchestration + deterministic fulfillment quote)
- **Spec:** `specs/features/3-agent-orchestration.md`. **ADR-0006** accepted and revised: provider sessions own an append-only transcript, which preserved thinking requires.
- **Implemented:**
  - providers: Anthropic (official SDK; adaptive thinking, effort, refusal fallbacks, prompt caching, fallback-aware usage) and scripted (simulated, no LLM);
  - the orchestrator: a manual tool-use loop with an allowlist, per-server single-scope tokens, correlation IDs, budgets (checked before tools run) and a grounding check;
  - the `quoting__prepare_fulfillment_quote` workflow: stock allocation, pricing, carton/weight freight per origin, business-day deadline from a shared holiday calendar, verdict, evidence digest;
  - migration 0005 (`agent_runs`, `agent_steps`, `quotes`);
  - catalog master-carton data (additive to 2c);
  - Keycloak client `promoops-agent`;
  - CLI `make agent`; demo steps 24–25.
- **Defects found and fixed:** D-19, D-20, plus 12 review findings (`docs/reviews/phase-3-review.md`).
- **Verification:**
  - `make test`: 549 passed.
  - `make test-e2e`: 32 passed.
  - `make demo`: complete.
  - The paid live test was not run.

## 2026-12-10: Phase 2d (object storage + product assets)
- **Spec:** `specs/features/2d-object-storage-artwork.md`.
- **ADR-0008:** SeaweedFS replaces MinIO, whose community images are no longer published; verified by a spike.
- **Implemented:**
  - deterministic synthetic assets and a shared registry;
  - migration 0004 (`product_assets` with size, SHA-256 and ETag/MD5);
  - boto3 adapter (HEAD off the event loop, presigning for the public host, TTL cap, forced download headers, no env proxies);
  - asset service with an integrity check before signing;
  - catalog-mcp `list_product_assets` and `get_product_asset_link`;
  - compose object storage (loopback-bound internals, isolated network, non-root, read-only) and a storage-seed job;
  - demo step 22.
- **Defects found and fixed:** D-17, D-18, plus 11 review findings (`docs/reviews/phase-2d-review.md`).
- **Verification:**
  - `make test`: 461 passed.
  - Fresh `make clean && make up && make seed`.
  - `make test-e2e`: 21 passed.
  - `make demo`: complete.

## 2026-12-10: Phase 2c (GraphQL catalog + catalog-mcp)
- **Spec:** `specs/features/2c-graphql-catalog.md`.
- **Implemented:**
  - Strawberry catalog simulator (workspace package; per-product decoration locations; alias, token and introspection limits; capped body; Bearer auth);
  - GraphQL adapter with fixed documents and typed variables, strict JSON-mode validation and canonical money;
  - deterministic Decimal pricing domain;
  - catalog-mcp with 4 tools;
  - compose services, Keycloak `catalog:read`, demo steps 19–22.
- **Defects found and fixed:** D-15, D-16, plus 11 review findings (`docs/reviews/phase-2c-review.md`).
- **Verification:**
  - `make test`: 424 passed.
  - `make test-e2e`: 15 passed.
  - `make demo`: complete.

## 2026-12-10: Phase 2b (carrier REST + logistics-mcp)
- **Spec:** `specs/features/2b-carrier-rest-logistics.md`.
- **Implemented:**
  - carrier REST simulator (FastAPI workspace package: deterministic zone rates, transit times, seeded shipments, token-bucket rate limit, fault injection);
  - shared resilience module;
  - Pydantic-validated HTTPX adapter (`Retry-After` cap, scoped retries, identity encoding, size cap);
  - business-day calendar;
  - migration 0003 (`warehouses.postal_code`);
  - logistics-mcp with 4 tools;
  - compose services `carrier-sim` and `logistics-mcp`;
  - Keycloak `logistics:read`;
  - demo steps 15–18;
  - timeout-budget validation in settings.
- **Defects found and fixed:** D-13, D-14, plus 10 review findings (`docs/reviews/phase-2b-review.md`).
- **Verification:**
  - `make test`: 341 passed.
  - Fresh `make clean && make up && make seed`.
  - `make test-e2e`: 13 passed.
  - `make demo`: complete.

## 2026-12-10: Phase 2a (legacy ERP over SOAP + orders-mcp)
- **Spec:** `specs/features/2a-legacy-erp-orders.md`. **ADR:** 0007 (contract-first SOAP; hand-written simulator because spyne is unmaintained; hardened zeep adapter).
- **Implemented:**
  - WSDL contract and legacy schema (`ORDHDR`/`ORDLIN`/`ORDSTH`/`CUSMST`/`STSMST`);
  - simulator workspace package with deterministic fault injection;
  - async zeep adapter with bounded transport and scoped retries;
  - order domain (lifecycle, delay rule, Decimal money);
  - orders-mcp with 3 tools;
  - shared MCP plumbing, with inventory-mcp refactored onto it;
  - migration 0002 (`upstream_error` outcome);
  - compose services erp-db, legacy-erp and orders-mcp;
  - Keycloak `orders:read` scope;
  - demo steps 8–14.
- **Defects found and fixed:** D-08 to D-12 (`docs/interview/FAILURES_AND_FIXES.md`), plus 12 review findings (`docs/reviews/phase-2a-review.md`).
- **Verification:**
  - `make test`: 239 passed.
  - `make test-e2e`: 11 passed.
  - `make demo`: complete.
  - lint and typecheck clean.

## 2026-12-10: Phase 0 (research, specs) and Phase 1 (secure MCP vertical slice)

**Specs:** `specs/*`, ADR-0001…0006, `docs/security/*`, `docs/mcp/compatibility-policy.md`.

**Key decisions:**
- MCP SDK 2.3.0 / protocol 2026-07-28 (ADR-0002).
- No gateway (ADR-0003).
- Keycloak with local JWT validation and scope-bound audiences (ADR-0004).
- A single Python distribution (ADR-0001).

### Implemented
- inventory-mcp: `check_stock_availability` over Streamable HTTP, an OAuth resource server, transport security, and an audit trail.
- Inventory domain rules, service and repository; the Alembic migration `0001`; idempotent seed data.
- FastAPI availability endpoint sharing the service; RFC 9457 errors; correlation-ID middleware; JSON logs with redaction.
- Typed MCP client and demo. Docker image, Compose stack, Keycloak realm-as-code, Makefile, generated local secrets.

### Commands executed and results (development machine, Windows 11, Docker Desktop 29.8)
| Command | Result |
|---|---|
| `uv run ruff check .` / `ruff format --check .` | All checks passed |
| `uv run mypy` (strict, `src/`) | No issues in 28 files |
| `make test` | 112 passed, 6 deselected (E2E), coverage 82% total (domain 96%, service 97%, jwt 97%, MCP server 95%, API 95%) |
| `make up` | All services healthy (postgres, keycloak 26.4, migrate exited 0, inventory-mcp, api) |
| `make seed` | 5 warehouses, 10 variants, 18 inventory levels |
| `make demo` | All 7 steps completed, including 401 (no token) and 403 (no scope) with real Keycloak tokens |
| `make test-e2e` | 6 passed |
| Mutation check (PyJWT `verify_aud` disabled) | Before fix D-01: wrong-audience tokens accepted at the MCP transport. After the fix: still rejected (SDK layer) |

### Defects found and fixed
D-01…D-07 in `docs/interview/FAILURES_AND_FIXES.md`. Review findings are in `docs/reviews/phase-1-review.md`.

### Independent review and fixes (same day)
- Two separate reviewer subagents (correctness, adversarial security) produced 14 + 17 findings. After de-duplication, every one was verified against the code or a reproduction.
- Fixed:
  - F-01/L-1: audit fail-open;
  - L-3: redaction gaps;
  - L-4: token `typ` check;
  - F-03/F-07/F-14: spec drift;
  - F-04/F-11/L-6: weak tests;
  - F-05: timeouts;
  - F-09: 404 problem+json;
  - F-10: client error codes;
  - F-12: undeclared dependency;
  - F-13: compose ordering;
  - I-2: exact host defaults.
- Deferred with documentation: M-1 (durable audit of rejections), L-2 (DB superuser role), I-4 (Swagger CDN).
- Post-fix: `make lint` clean, `make typecheck` clean, `make test` **129 passed**, `make test-e2e` **6 passed**, `make demo` complete after a rebuild.
