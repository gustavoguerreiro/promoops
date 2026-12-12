# Runbook: application database unavailable

**Impact:** almost everything. MCP tools, the API, the audit trail and jobs all need PostgreSQL. Readiness probes fail, so orchestrators stop routing traffic.

## Symptoms
- `/health/ready` returns 503 with `{"checks": {"database": "error"}}` on the API and the MCP servers.
- A burst of 5xx in `promoops_http_requests_total{status_class="5xx"}`, and `tool_internal_error` log lines.

## Confirm
```bash
docker compose ps postgres
docker compose exec postgres pg_isready -U promoops
curl -s localhost:8000/health/ready
docker compose logs --since 10m api | grep -E '"(readiness_check_failed|unhandled_exception)"'
```
```promql
sum by (service) (rate(promoops_http_requests_total{status_class="5xx"}[5m]))
```
`/health/live` stays 200 on purpose: the processes are healthy and only their dependency is not. Restarting them would not help.

## Recover
1. `docker compose up -d postgres --wait`. Services reconnect through their connection pools; no restart is needed.
2. If the volume is lost: `make clean && make up && make seed` rebuilds the synthetic data. Audit and approval history is lost with it, which is acceptable for the local demo only. Production backup assumptions are in the Terraform docs (6c).
3. Statement timeouts (`PROMOOPS_DB_STATEMENT_TIMEOUT_MS`) keep a slow database from holding requests forever.
4. While the database is down, job metrics go silent too: a run that cannot write its `job_executions` record fails before it records a metric. Silence on `promoops_job_runs_total` with `up == 1` points here.
5. The pending-approvals gauge shows no value (NaN) while it cannot be refreshed, not a stale count.
