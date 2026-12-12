# Runbook: background worker failure

**Impact:** no monitoring runs. Alerts stop updating (existing ones stay as they were), integration checks stop, and uncertain PO executions are not reconciled. User-facing reads keep working.

## Symptoms
- The Overview's "Background jobs" panel shows old times; the Integrations page shows old "Checked" times.
- Prometheus target `worker:9464` is down, or `promoops_job_runs_total` stops growing.

## Confirm
```promql
sum by (job_name, status) (increase(promoops_job_runs_total[15m]))
up{instance="worker:9464"}
```
```bash
docker compose ps worker beat redis
docker compose logs --since 15m worker | grep -E '"(job_finished|job_failed)"'
docker compose exec postgres psql -U promoops -d promoops -c "select job_name,status,error_code,started_at from job_executions order by started_at desc limit 10;"
```
**Reading the run records:**
- `FAILED` + `TIME_LIMIT_EXCEEDED`: the run hit its deadline (lock TTL − 30 s).
- `FAILED` + `ABANDONED`: a worker died mid-run; the next run closed the record.
- `SKIPPED_LOCKED` repeatedly: a run is stuck holding the lock. The lock expires after its TTL (300 s; 900 s for reconciliation).
- Upstream codes (`ERP_UNAVAILABLE` and similar): see the runbook for that system.

## Recover
1. `docker compose up -d redis worker beat --wait`.
2. Nothing to replay:
   - beat ticks expire after one interval, so no backlog runs;
   - every job is idempotent;
   - `make jobs` runs them all once, right now.
3. If Redis lost its data, that is fine: it holds only queued ticks, locks and cache entries.
4. Details: `specs/features/5-background-and-dashboard.md` §9.
