# Feature 5 — Background processing, operational alerts, caching and the operations dashboard

Status: **Locally verified** (2026-12-11; independent review: see `docs/reviews/phase-5-review.md`). Phase 5. Scope is exactly the master prompt's Phase 5 list (§33), detailed by §18 (background processing) and §19 (frontend). Observability (§20) is Phase 6. Related: FR-12, FR-13, specs 2a–4c.

## 1. Problem statement
- **Data:** the platform answers questions, but nobody watches it in the background, and staff have no interface besides the CLI.
- **Gap 1, monitoring:** operations needs deterministic background monitoring that raises alerts.
- **Gap 2, the interface:** a credible internal dashboard for the workflows that already exist: asking the agent, checking stock and orders, approving, auditing, watching the integrations and the LLM spend.

## 2. Functional requirements
| ID | Requirement |
|---|---|
| FR-5-1 | **Workers:** Celery worker + beat with Redis as broker. Each job has: <br>• a fixed task name; <br>• bounded retries with backoff, for transient upstream errors only; <br>• a Redis lock per job, so one instance runs at a time; <br>• a `job_executions` record (status `SUCCEEDED` / `FAILED` / `SKIPPED_LOCKED`, error code, summary); <br>• idempotent effects; <br>• warm shutdown (the Celery default). <br>A failed run is visible in the dashboard and in its record, and recovers by re-running the job |
| FR-5-2 | **Jobs**, every one built from the shared services and none calling MCP: <br>• `monitor_inventory`: low stock, i.e. available to promise below safety stock per SKU and warehouse (the existing inventory rule; CRITICAL at or below zero), and stale data; <br>• `monitor_orders`: delayed orders (existing rules) and **orders at risk** (open, not yet late, expected delivery after the requested in-hands date); <br>• `monitor_shipments`: carrier exceptions; <br>• `check_integrations`: ERP, carrier, catalog, object storage, identity provider: status, latency, last success, error code. Probes run **sequentially** with a 5 s timeout each, so one client's synchronous work cannot inflate the others' latency; DEGRADED above 1500 ms; <br>• `reconcile_executions`: the 4c reconciler, now scheduled |
| FR-5-3 | **Alerts:** `operational_alerts` are upserted by `dedupe_key`, so re-running a job never duplicates an alert. An alert whose condition clears is resolved by the next successful **complete** run; a truncated scan resolves nothing. A resolved alert that returns reopens with a new `first_seen_at`. Each alert has a kind, severity, subject, message, details, first/last seen, status, source job |
| FR-5-4 | **Redis caching (read-through, API side):** the ERP open-order list (30 s) and per-order status and purchase-order reads (60 s) used by the dashboard. These are the expensive upstream reads (paged SOAP). Every cached response keeps its original `retrieved_at`, so the freshness shown stays honest. If Redis is unavailable or an entry is corrupt, the read degrades to a direct call. Hits and misses are logged. *Changed from the first draft:* catalog reads are not cached, because the catalog service stamps its own `retrieved_at` per call and is cheap; caching it would add staleness without a measured need |
| FR-5-5 | **Dashboard API** for human tokens only (`azp` ∈ the login clients), one scope per page (§4): <br>• `GET /api/v1/me` <br>• `GET /api/v1/overview` <br>• `GET /api/v1/alerts` <br>• `GET /api/v1/inventory/levels` <br>• `GET /api/v1/orders`, `GET /api/v1/orders/{po}` <br>• `GET /api/v1/shipments/{tracking}` <br>• `GET /api/v1/agent/history` (the caller's own runs; `GET /api/v1/agent/runs/{id}` already existed) <br>• `GET /api/v1/me/customers` <br>• the approvals endpoints, extended with history and execution status <br>• `GET /api/v1/audit/tool-invocations`, `GET /api/v1/audit/decisions` <br>• `GET /api/v1/integrations`, `GET /api/v1/jobs` <br>• `GET /api/v1/llm-usage` |
| FR-5-6 | **Frontend** (React, TypeScript, Vite, Tailwind CSS, shadcn/ui, TanStack Query and Table, Lucide), with these pages: <br>• Overview; <br>• Assistant: chat history, suggested questions, structured answers, tool summaries, quote preview, and a "create draft" action through the agent; <br>• Inventory; <br>• Orders: list, filters (all / delayed / at risk, PO search), details, timeline, shipment lookup by tracking number. The synthetic ERP has no PO-to-tracking link, so shipments are looked up by number or picked from the open shipment exceptions (KNOWN_LIMITATIONS); <br>• Approvals: pending, review, approve/reject with the digest, history, execution status; <br>• Audit and activity; <br>• Integrations; <br>• LLM usage. <br>Login is the Keycloak Authorization Code + PKCE flow (`promoops-web`). Every page uses real backend data and has loading, empty, unauthorized, error and partial-data states. Synthetic data and simulated services are labelled |
| FR-5-7 | **Roles shape the UI:** pages the user's token cannot reach are hidden from navigation, and refused by the API (the UI is never the control) |
| FR-5-8 | **E2E:** Playwright (`make test-web`) drives the real stack through the real Keycloak login. Rita asks the primary question, sees the quote, creates a draft; Otto approves it; a requester sees the separation-of-duties lock; Andy sees the audit and usage; navigation differs by role and the API refuses a hidden page; an upstream 503 renders an understandable error state (the 503 is injected with `page.route`; real upstream failures are covered by the API and job tests) |

## 3. Non-functional requirements
- **Visual language:** information-dense tables, neutral palette with teal accents, compact navigation. No decorative charts, gradients or fake metrics.
- **Tokens in the browser:** the access token is kept in session storage by `oidc-client-ts`, the refresh token is used for silent renew, and logout clears both.
- **CORS:** the API allows exactly the dashboard origin (`http://localhost:5180`; port 5180 rather than Vite's default 5173 to avoid clashing with other local projects), methods GET/POST, no credentials (bearer tokens only).
- **Run interval:** the jobs run every 60 s (reconciliation every 120 s), configurable.

## 4. Authorization
| Endpoint group | Scope | Roles (via role-gated scopes) |
|---|---|---|
| overview, alerts, integrations, jobs | any of the scopes below; each job's run summary only with that job's data scope | any business role |
| inventory | `inventory:read` | sales, support, warehouse, ops |
| orders, shipments | `orders:read` / `logistics:read` | sales, support, ops. The shipment lookup lives on the Orders page; warehouse operators (`logistics:read` only) see shipment exceptions as alerts on the Overview, and the shipments endpoint accepts their token |
| assistant | `agent:run` | sales, support, warehouse, ops |
| approvals | `orders:approve` | ops |
| audit, LLM usage | `audit:read` (new; audience promoops-api) | auditor, ops |

The overview shows only the sections the caller's scopes allow.

## 5. Data model (migration 0008)
- **`operational_alerts`:**
  - `id`, `kind`, `severity` ∈ {INFO, WARNING, CRITICAL}, `dedupe_key` (UNIQUE), `subject`, `message`, `details` JSONB;
  - `status` ∈ {OPEN, RESOLVED}, `first_seen_at`, `last_seen_at`, `resolved_at`, `source_job`.
- **`job_executions`:** `id`, `job_name`, `task_id`, `status`, `started_at`, `finished_at`, `duration_ms`, `error_code`, `summary` JSONB.
- **`integration_checks`:** `id`, `integration`, `status` ∈ {UP, DEGRADED, DOWN}, `latency_ms`, `error_code`, `checked_at`, `last_success_at`.

## 6. Failure scenarios
| Scenario | Behaviour |
|---|---|
| ERP down during `monitor_orders` | The run is recorded `FAILED` with `ERP_UNAVAILABLE`. Existing alerts stay open (no false resolution). The integration check shows DOWN |
| Redis down | Jobs cannot be dispatched (documented). Cache reads fall back to direct calls after a 0.3 s socket timeout. Redis runs with `noeviction`, so broker and lock keys are never evicted |
| Two workers start the same job | The second records `SKIPPED_LOCKED` |
| A run would outlive its lock | JobRunner cuts it off 30 s before the lock TTL (`TIME_LIMIT_EXCEEDED`); Celery's hard `time_limit` equals the TTL as a backstop. TTLs: 300 s, reconciliation 900 s |
| A worker dies mid-run | The task is re-queued (`acks_late`, `reject_on_worker_lost`); the dead run's `RUNNING` row is closed as `FAILED`/`ABANDONED` by the next run |
| Worker down for a while | Beat ticks expire after one interval, so no backlog replays on restart |
| The ERP is slow for the dashboard | Each upstream read is bounded by `orders_tool_timeout_seconds` (503 `UPSTREAM_TIMEOUT`); concurrent cache misses share one load |
| The API cannot reach the ERP for the order list | 503 problem+json. The page shows an error state; other pages still work |

## 7. Acceptance criteria
| ID | Criterion |
|---|---|
| AC5-01 | Alerts are created by real job runs, and re-runs do not duplicate them (integration + E2E) |
| AC5-02 | An approval made in the UI changes the backend state (Playwright) |
| AC5-03 | Each role sees exactly its pages; direct API calls without the scope are refused (unit + Playwright) |
| AC5-04 | Loading, empty, error and unauthorized states exist on every page (Playwright: at least the error and unauthorized ones) |
| AC5-05 | The cache keeps the original `retrieved_at`, and the system survives Redis being unavailable (unit) |

## 8. Trade-offs
- **Seed:** one ERP order (PO-10253) is in production, not late, but expected after its in-hands date, so the at-risk rule has real data.
- **Jobs call the shared services directly**, not MCP: they run as a trusted backend identity. MCP is the boundary for model-driven access.
- **Dev server only:** the dashboard runs as a Vite dev server in Phase 5; container packaging is Phase 6.

## 9. Operations runbook (background jobs)
| Situation | What you see | Recovery |
|---|---|---|
| A job failed on an upstream error | `job_executions` row `FAILED` with the upstream code (e.g. `ERP_UNAVAILABLE`); the Integrations page shows the system DOWN | Nothing to do: Celery retries up to 3 times with backoff (5 s, capped at 60 s), then beat schedules the next run. Alerts are not resolved by a failed run |
| A job failed on a bug or a rejected input | `FAILED` with `INTERNAL_ERROR` or the domain code; the worker log has the stack trace (`job_failed`) | Not retried (retrying cannot help). Fix the cause, then run it again: `make jobs` (or wait for the schedule) |
| A run is reported `SKIPPED_LOCKED` repeatedly | Another run still holds the job lock | The lock expires after 300 s even if its worker died. Check the worker logs for a hung run |
| Worker stopped | No new `job_executions` rows; the Overview's "Background jobs" panel shows stale times | `docker compose up -d worker beat`. Runs are idempotent, so catching up is safe |
| Redis lost | Jobs are not dispatched; dashboard reads fall back to direct upstream calls | Restart `redis`. It keeps no state that matters: beat re-schedules, the cache is rebuilt |
| Metrics | Each run records its duration and counts (scanned, alerts open/resolved) in `job_executions.summary`; Prometheus metrics are Phase 6 | — |
