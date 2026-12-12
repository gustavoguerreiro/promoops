# Feature 6a — Observability and the complete container deployment

Status: **Locally verified** (2026-12-12; independent review: `docs/reviews/phase-6a-review.md`). Phase 6, first slice. Scope: master prompt §20 (observability) and §21 (Docker), as listed in §33 Phase 6 ("complete Docker deployment", "observability stack"). Kubernetes, Argo CD (6b), CI and Terraform (6c) are separate slices. Related: specs 1–5, `specs/DEPLOYMENT.md`.

## 1. Problem statement
- **Gap 1, visibility:** the platform logs structured JSON with correlation IDs, but it has no metrics and no traces. An operator cannot see request rates, tool failures, cache behaviour, job outcomes or LLM spend over time, nor follow one request from the API through the agent into the MCP servers and the upstream systems.
- **Gap 2, the dashboard is not deployable:** it runs only as a Vite dev server.

## 2. Functional requirements
| ID | Requirement |
|---|---|
| FR-6a-1 | **Metrics** (Prometheus text format) from every Python service, served on a **separate internal port** (`9464`, never published to the host), so `/metrics` does not sit beside authenticated routes. Metric families: <br>• `promoops_http_requests_total` / `promoops_http_request_duration_seconds` (labels: service, method, route template, status class); <br>• `promoops_mcp_tool_invocations_total` / `..._duration_seconds` (server, tool, outcome); <br>• `promoops_integration_calls_total` / `..._duration_seconds` (integration, outcome); <br>• `promoops_auth_failures_total` (service, reason ∈ unauthenticated (401), forbidden (403)): counted by status in the HTTP middleware, so it also covers the MCP SDK's own transport rejections; the API logs each refusal's stable code (`api_request_refused`); <br>• `promoops_cache_requests_total` (result ∈ hit, miss, error); <br>• `promoops_job_runs_total` / `promoops_job_duration_seconds` (job_name, status); not `job`, which Prometheus reserves for the scrape target; SKIPPED_LOCKED runs are counted without a duration; <br>• `promoops_pending_approvals` (gauge, API only, refreshed from the database every 15 s; NaN while the refresh fails, never a stale count); <br>• `promoops_agent_runs_total` (mode, status), `promoops_llm_tokens_total` (mode, model, kind ∈ input, output, cache_read), `promoops_llm_estimated_cost_usd_total` (mode, model) |
| FR-6a-2 | **Label hygiene:** labels come from closed sets or route templates only. No user IDs, subjects, SKUs, PO numbers, tracking numbers, correlation IDs or free text. A unit test asserts every label value of every family belongs to its allowed set or pattern |
| FR-6a-3 | **Traces** (OpenTelemetry, OTLP over HTTP), **opt-in** (`PROMOOPS_TRACING_ENABLED=true`, endpoint `PROMOOPS_OTLP_ENDPOINT`): <br>• FastAPI server spans named by route template; <br>• MCP server spans from the MCP SDK itself, joined to the agent's trace through the MCP `_meta` field (the SDK's HTTP client is not httpx, so no `traceparent` header); <br>• httpx client spans for upstream calls; <br>• SQLAlchemy in the API and MCP servers (not in the worker, whose engines are per run); <br>• Celery tasks; <br>• manual spans for the agent run, model turns and tool calls. <br>Every span leaves through a **redacting exporter**: no URLs, query strings, user agents, client addresses or headers; identifier-shaped values (PO, tracking, customer, factory order numbers, UUIDs) masked in names and attributes; no exception events or status descriptions (exception text can carry identifiers or SQL parameters). Errors are marked by status and a stable `error.type` |
| FR-6a-4 | **Logs ↔ traces:** JSON log lines include `trace_id`/`span_id` when a span is active, beside the existing `correlation_id`. Redaction rules are unchanged |
| FR-6a-5 | **Stack (Compose profile `observability`):** Prometheus (scrapes every service's `:9464`), Jaeger (OTLP receiver and trace UI), Grafana with a provisioned Prometheus datasource and a "PromoOps operations" dashboard covering every FR-6a-1 family. Host ports bind to 127.0.0.1. `make obs-up` starts the stack with tracing on |
| FR-6a-6 | **Dashboard container:** `web/Dockerfile`, a multi-stage build (Node build → unprivileged nginx) with SPA routing, long-cache hashed assets, a strict Content-Security-Policy (`script-src 'self'`, `connect-src` limited to the API and Keycloak origins, `frame-ancestors 'none'`) and security headers; non-root, read-only root filesystem, health check. It runs in Compose on `127.0.0.1:5180`, so `make up` serves the dashboard; `make web-dev` keeps the Vite dev server |
| FR-6a-7 | **Runbooks** in `docs/runbooks/` for: ERP unavailable; carrier timeout; MCP server unavailable; background worker failure; database unavailable; elevated authorization failures; purchase order in an uncertain state. Each has symptoms, the metric/log/trace queries that confirm it, and recovery steps, with real metric names |

## 3. Non-functional requirements
- **Off by default:** with tracing disabled, no exporter is created and no network call is attempted. Metrics are always on: cheap, internal port only.
- **Failure isolation:** telemetry never breaks a request. An exporter outage drops spans; a metric error is swallowed, and the first one is logged at WARNING.
- **Multiprocess worker:** Celery prefork children share metrics through `PROMETHEUS_MULTIPROC_DIR` (tmpfs, emptied at start). The worker's main process serves the merged view. Exiting children flush their spans and mark their metric files dead; health checks and `make jobs` run without the variable, so short-lived processes leave no files.
- **No new secrets in telemetry:** Grafana's admin password comes from `.env` (generated by `make bootstrap`); anonymous access is off.

## 4. Acceptance criteria
| ID | Criterion |
|---|---|
| AC6a-01 | Each metric family is produced by real code paths (unit/integration tests), and label values stay inside their allowed sets |
| AC6a-02 | With the observability profile up, Prometheus reports every target `up`, and after `make demo` the dashboard's panels have data (E2E) |
| AC6a-03 | One agent run through the API appears in Jaeger as one trace containing API, agent, MCP-server and upstream spans (E2E) |
| AC6a-04 | The dashboard image builds, runs as non-root with a read-only filesystem, serves the CSP header, and the Playwright suite passes against the container |
| AC6a-05 | Tracing disabled ⇒ no exporter, no OTLP traffic (unit) |

## 5. Trade-offs
- **No OpenTelemetry Collector locally:** services export straight to Jaeger's OTLP endpoint. One less container on a developer machine; a collector belongs in the Kubernetes path (6b) if anywhere.
- **Pull metrics, push traces:** Prometheus scraping is the simplest model for metrics; OTLP is the standard for traces.
- **The pending-approvals gauge is refreshed by the API every 15 s** (one indexed count), not kept as a counter that could drift and not queried on the scrape thread, which is synchronous.
