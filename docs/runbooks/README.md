# Runbooks

Operational runbooks for the local PromoOps stack (spec 6a, FR-6a-7). Every metric, log event and code named here exists in the code. All systems behind PromoOps are local simulators.

**Where to look:**
- **Metrics:** Prometheus http://localhost:9090 and the Grafana dashboard "PromoOps operations" (http://localhost:3000). Start them with `make obs-up`.
- **Traces:** Jaeger http://localhost:16686. Tracing is on only after `make obs-up`.
- **Logs:** `docker compose logs <service>`. Every line is JSON with `correlation_id` and, when tracing is on, `trace_id`/`span_id`.
  - One API request: `docker compose logs api | grep <correlation_id>` (the `X-Correlation-ID` response header).
  - One agent run across services: the agent sends its **run ID** as the correlation ID of every MCP call, so `docker compose logs orders-mcp catalog-mcp logistics-mcp inventory-mcp | grep <run_id>`. With tracing on, the run's `trace_id` finds all of it in Jaeger.

| Runbook | Typical first signal |
|---|---|
| [ERP unavailable](erp-unavailable.md) | `promoops_integration_calls_total{integration="legacy_erp",outcome!="ok"}` rising; Integrations page shows legacy_erp DOWN |
| [Carrier timeout](carrier-timeout.md) | `outcome="CARRIER_TIMEOUT"` on `carrier_api` |
| [MCP server unavailable](mcp-server-unavailable.md) | Prometheus target down; agent answers marked "Partial answer" |
| [Background worker failure](worker-failure.md) | No new `promoops_job_runs_total`; Overview job times stale |
| [Database unavailable](database-unavailable.md) | `/health/ready` 503; 5xx across services |
| [Elevated authorization failures](authorization-failures.md) | `promoops_auth_failures_total` rate above baseline |
| [Purchase order in an uncertain state](po-execution-uncertain.md) | execution status `EXECUTION_UNCERTAIN` or `NEEDS_ATTENTION` |
