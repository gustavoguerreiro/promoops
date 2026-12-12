# Phase 6a review: observability and the complete container deployment

Date: 2026-12-12.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code.
- **What it checked:**
  - the code against the installed library sources (Starlette, FastAPI, prometheus_client, the OpenTelemetry SDK and instrumentations, the MCP SDK);
  - the running stack, with read-only queries to Prometheus, Jaeger, Grafana and the dashboard, and `ls` inside the worker.
- **What it ran:** the telemetry unit tests, `ruff`, `mypy`. It did not run the E2E suites, because they start agent runs.
- The main agent verified each finding before fixing it. **Human review:** not performed.

**Overall verdict from the reviewer:**
- Metric labels are templates and closed sets, `/metrics` and OTLP are not reachable from the host, and the container and CSP are sound.
- The defects were a label collision that broke the job panels, and identifiers and exception text in exported spans.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R6a-01 | **High** | The `job` metric label collides with Prometheus's target label (renamed to `exported_job`): the job panels collapsed into one series, and a runbook query always returned nothing | Reproduced live | Label renamed to `job_name`; dashboard, runbooks and spec updated | Unit: no family may use `job`. E2E: every dashboard expression evaluates, and job series split by `job_name` |
| R6a-02 | Medium | Generic ASGI spans named by raw path (`GET /api/v1/orders/PO-10247`, UUIDs) and carrying URLs, query strings, user agent and client IP | Reproduced in Jaeger | FastAPI spans named by route template (send/receive sub-spans excluded); no ASGI spans on MCP servers (the SDK's own spans are used). A redacting exporter drops URL, user-agent, client and header attributes and masks identifier-shaped values in names and attributes | `test_redaction_strips_identifiers_urls_clients_and_exceptions`; E2E `test_no_service_exports_identifiers_urls_or_exception_text` |
| R6a-03 | Medium | Exception messages and stack traces (identifiers, SQL parameters) exported as span events and status descriptions, bypassing log redaction | Read | Manual spans use `record_exception=False` and set an error status plus a stable `error.type`. The exporter drops `exception` events and every status description | `test_spans_record_status_and_code_not_exception_text`; the E2E above |
| R6a-04 | Medium | Multiprocess metric files grew without bound: each health check or `make jobs` process created one (31 files in 14 min) | Reproduced in the container | The pending gauge is created lazily (API only). Health check and `make jobs` run without `PROMETHEUS_MULTIPROC_DIR`. Exiting children mark their files dead | `test_pending_gauge_exists_only_where_it_is_set` |
| R6a-05 | Medium | Auth-failure reasons in the spec (`invalid_token`, ...) did not match the code (status-based) | Read | Spec aligned to `unauthenticated`/`forbidden` (which also counts the MCP SDK's own rejections). The API now logs every 401/403 with its stable code (`api_request_refused`); the runbook uses it | Runbook; unit `test_401_and_403_count_as_auth_failures` |
| R6a-06 | Medium | Four runbook claims untrue: "`make seed` re-applies the ERP password"; "the health check covers the database"; correlation-ID grep across API and MCP logs; the job-label queries | Read | Corrected. The ERP password is read at start, so the fix is to recreate the simulator and its clients. The container health check is liveness only. The agent's run ID is the MCP correlation ID | — |
| R6a-07 | Low | The MCP client uses its own HTTP stack (not httpx): no `traceparent` header, so ASGI server spans on the MCP servers were orphan roots | Reproduced in Jaeger | ASGI spans removed from the MCP servers; the MCP SDK propagates context in `_meta` (verified: one trace spans API and all four servers). Comment and spec corrected | E2E `test_agent_run_is_one_distributed_trace` |
| R6a-08 | Low | Pending gauge exported as 0 by every process, stale on database failure, refresher not awaited, and a root SQL trace every 15 s | Read | API only; NaN on failure; awaited before engine disposal; instrumentation suppressed inside the refresher | Gauge unit test |
| R6a-09 | Low | Histogram buckets stopped at 10 s (tool timeouts are 12–15 s) and 30 s (agent runs up to 120 s) | Read | Tool and upstream buckets reach 60 s; HTTP buckets reach 180 s | — |
| R6a-10 | Low | A Redis error counted as error *and* miss; `SKIPPED_LOCKED` observed a 0 s duration | Read | One lookup, one result; skipped runs counted without a duration. The database runbook explains that job metrics go silent while the database is down | `test_each_cache_lookup_is_counted_once` |
| R6a-11 | Low | Forked worker children exit without flushing spans; no SQL spans in the worker; metric failures logged only at DEBUG | Read | Children flush on `worker_process_shutdown`; the first metric failure logs at WARNING. Worker SQL spans are documented as out of scope (per-run engines) | — |
| R6a-12 | Low | Tests checked `count(family)`, not the dashboard; no container test; status docs not updated | Read | Added: every dashboard expression is evaluated; trace privacy across every service; container hardening and headers (`test_web_container_e2e.py`). Docs updated | Listed above |

## Checked and found sound by the reviewer
- **Metrics middleware:** Starlette and FastAPI both set the route template. Unmatched paths and CORS preflights become `unmatched`. The middleware runs outermost, so it sees the final 401/403 from the FastAPI dependencies and the MCP SDK. No raw path, user, PO number, tracking number or correlation ID appeared in any live label.
- **Exposure:** `/metrics` (:9464) and OTLP (:4318) are unreachable from the host. Everything else binds to 127.0.0.1. Grafana refuses anonymous access, sign-up is off, and its password is generated.
- **Multiprocess worker:** the environment is set before import and the directory is wiped at start; children merge correctly.
- **Tracing:** the tracer is created per child after the fork. The OTLP exporter uses urllib3, so it cannot trace itself. Export happens on the batch thread, off the request path. Setup failures are caught.
- **Trace content:** SQL spans have statements without bound parameters. No question text or tokens were found in attributes.
- **Container and CSP:** the CSP fits the build (no inline scripts; connect-src is the API and Keycloak; silent renew uses a refresh token, no iframe). Security headers are set. The container is non-root, read-only, with all capabilities dropped.
- **Runbooks:** every log event, outcome code, SQL column, interval and TTL cited exists in the code.
